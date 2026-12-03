"""Orbit collector tests: synthetic /proc & sysfs fixtures in temporary directories."""
from contextlib import contextmanager
import time

import http.client
import http.server
import importlib.util
import json
import os
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('orbit_collector', ROOT / 'collector.py')
collector = importlib.util.module_from_spec(spec)
spec.loader.exec_module(collector)


@contextmanager
def fake_tree(tree):
    tmp = tempfile.TemporaryDirectory()
    base = Path(tmp.name)
    for name, content in tree.items():
        path = base / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content)
    try:
        yield base
    finally:
        tmp.cleanup()


CPU_IDLE = 'cpu  100 0 100 700 0 0 0 0 0 0\n'
CPU_BUSY = 'cpu  200 0 100 800 0 0 0 0 0 0\n'
CORES_IDLE = 'cpu0 50 0 50 350 0 0 0 0 0 0\ncpu1 50 0 50 350 0 0 0 0 0 0\n'
CORES_BUSY = 'cpu0 110 0 50 410 0 0 0 0 0 0\ncpu1 110 0 50 410 0 0 0 0 0 0\n'


class ReaderTests(unittest.TestCase):
    def test_cpu_usage_between_samples(self):
        with fake_tree({'stat': CPU_IDLE + CORES_IDLE}) as base:
            sampler = collector.Sampler()
            with patch.object(collector, 'PROC', base):
                first = sampler.cpu()
                self.assertIsNone(first['usage'])
                self.assertEqual(len(first['cores']), 2)
            (base / 'stat').write_text(CPU_BUSY + CORES_BUSY)
            with patch.object(collector, 'PROC', base):
                second = sampler.cpu()
            self.assertAlmostEqual(second['usage'], 50.0, delta=0.5)
            self.assertAlmostEqual(second['cores'][0], 50.0, delta=2)

    def test_memory_parses_procinfo(self):
        meminfo = ('MemTotal:       32678832 kB\nMemFree:        1756160 kB\n'
                   'MemAvailable:  24446540 kB\nBuffers:         111608 kB\n'
                   'Cached:         20242552 kB\nSReclaimable:    1200000 kB\n'
                   'SwapTotal:      33554432 kB\nSwapFree:       32421888 kB\n')
        with fake_tree({'meminfo': meminfo}) as base:
            with patch.object(collector, 'PROC', base):
                mem = collector.Sampler.memory()
        self.assertEqual(mem['total'], 32678832 * 1024)
        self.assertEqual(mem['available'], 24446540 * 1024)
        self.assertAlmostEqual(mem['used'], (32678832 - 24446540) * 1024)
        self.assertEqual(mem['swap_used'], (33554432 - 32421888) * 1024)
        self.assertGreater(mem['cached'], 20 * 1024 * 1024 * 1024)

    def test_load_and_uptime(self):
        with fake_tree({'loadavg': '9.38 9.56 8.38 3/523 41234\n',
                        'uptime': '84840.25 160000.11'}) as base:
            with patch.object(collector, 'PROC', base):
                load = collector.Sampler.load()
                uptime = collector.Sampler.uptime()
        self.assertEqual(load['avg'], [9.38, 9.56, 8.38])
        self.assertEqual(load['procs'], 523)
        self.assertEqual(uptime, 84840)

    def test_diskstats_rates_skip_partitions(self):
        first = ('   7       0 sda 100 0 200 0 5 0 100 0 0 1000 0 0 0 0 0 0\n'
                 '   7       1 sda1 50 0 100 0 2 0 40 0 0 500 0 0 0 0 0 0\n')
        second = '   7       0 sda 200 0 400 0 25 0 300 0 0 2000 0 0 0 0 0 0\n'
        with fake_tree({'diskstats': first}) as base:
            sampler = collector.Sampler()
            with patch.object(collector, 'PROC', base):
                one = sampler.disks()
            (base / 'diskstats').write_text(second)
            with patch.object(collector, 'PROC', base):
                two = sampler.disks()
        self.assertIn('sda', one)
        self.assertNotIn('sda1', one)
        self.assertEqual(two['sda']['r'], (400 - 200) * 512)
        self.assertEqual(two['sda']['w'], (300 - 100) * 512)

    def test_network_reads_sysfs(self):
        tree = {
            'class/net/eth0/statistics/rx_bytes': '1000',
            'class/net/eth0/statistics/tx_bytes': '500',
            'class/net/eth0/operstate': 'up',
            'class/net/lo/statistics/rx_bytes': '9',
            'class/net/lo/statistics/tx_bytes': '9',
            'class/net/lo/operstate': 'unknown',
        }
        with tempfile.TemporaryDirectory() as sysdir:
            base = Path(sysdir)
            for name, content in tree.items():
                path = base / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(content)
            sampler = collector.Sampler()
            with patch.object(collector, 'SYS', base):
                first = sampler.network()
            (base / 'class/net/eth0/statistics/rx_bytes').write_text('2000')
            (base / 'class/net/eth0/statistics/tx_bytes').write_text('1500')
            with patch.object(collector, 'SYS', base):
                second = sampler.network()
        self.assertIn('eth0', first)
        self.assertNotIn('lo', first)
        self.assertIsNone(first['eth0']['rx'])
        self.assertEqual(second['eth0']['rx'], 1000 / collector.INTERVAL)
        self.assertEqual(second['eth0']['tx'], 1000 / collector.INTERVAL)

    def test_cgroup_usage_and_cpu_math(self):
        with tempfile.TemporaryDirectory() as cgroupdir:
            base = Path(cgroupdir)
            scope = base / 'system.slice' / ('docker-' + 'a' * 64 + '.scope')
            scope.mkdir(parents=True)
            (scope / 'cpu.stat').write_text('usage_usec 3000000\nuser_usec 1\nsystem_usec 2\n')
            (scope / 'memory.current').write_text('1000\n')
            (scope / 'memory.stat').write_text('anon 100\nfile 500\ninactive_file 200\n')
            (scope / 'memory.max').write_text('8000\n')
            (scope / 'io.stat').write_text('8:0 rbytes=30 wbytes=40 rios=1 wios=2\n')
            with patch.object(collector, 'CGROUP_BASE', base):
                usage = collector.cgroup_usage('a' * 64)
        self.assertEqual(usage['cpu_usec'], 3000000.0)
        self.assertEqual(usage['mem'], 800)
        self.assertEqual(usage['limit'], 8000.0)
        self.assertEqual(usage['blk_r'], 30)
        self.assertEqual(usage['blk_w'], 40)
        self.assertIsNone(collector.cgroup_usage('b' * 64))
        now = dict(usage)
        before = dict(usage, cpu_usec=1000000.0)
        # 2e6 usec over 1s on 12 cores = 2% of one core = 0.17% of the box... usec math:
        # 2_000_000 / (1_000_000 * 12) * 100 = 16.67%
        self.assertAlmostEqual(collector.cpu_percent(now, before, 12, 1.0), 16.67, delta=0.01)
        self.assertIsNone(collector.cpu_percent(dict(now, cpu_usec=1), before, 12, 1.0))
        self.assertIsNone(collector.cpu_percent(now, before, 12, 0))


class StoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Path(self.tmp.name) / 'm.db'
        self.store = collector.Store(self.db)

    def tearDown(self):
        self.tmp.cleanup()

    @staticmethod
    def sample(ts, cpu=10.0, running=21):
        return {'t': ts, 'cpu': cpu, 'cores': [[cpu], [cpu / 2]],
                'mem': {'total': 32e9, 'used': 8e9, 'cached': 4e9, 'available': 20e9,
                        'swap_total': 32e9, 'swap_used': 1e9},
                'load': {'avg': [1.0, 2.0, 3.0], 'running': 3, 'procs': 500, 'last_pid': 1},
                'uptime': 1000,
                'net': {'eth0': {'rx': 100.0, 'tx': 50.0, 'operstate': 'up',
                                 'rx_bytes': 1e6, 'tx_bytes': 5e5, 'speed': 1000}},
                'net_primary': 'eth0',
                'io': {'sda': {'r': 10.0, 'w': 5.0, 'util': 1.0, 'reads': 1, 'writes': 1}},
                'vol': {'/vol1': {'total': 2e12, 'used': 6e11, 'free': 1.4e12}},
                'temp': {'cpu': 38.0},
                'docker': {'running': running, 'total': running, 'cpu': 100.0, 'mem': int(4e9)},
                'docker_error': None}

    def test_rollup_history_and_padding(self):
        now = 1_800_000_000
        base = now - 3600
        for i in range(120):
            ts = base + i * 30
            self.store.push(self.sample(ts, cpu=10.0 + i % 7), 'test')
            self.store.persist_containers(ts, [{'name': 'web', 'state': 'running',
                                                'cpu': 2.5, 'mem': int(1e8)}])
        for minute in range(base // 60 * 60, now // 60 * 60, 60):
            self.store.rollup('test', minute)
        hist = self.store.history('1h', 'test')
        times = hist['system']['t']
        self.assertTrue(times)
        size = len(times)
        self.assertEqual(len(hist['system']['cpu']), size)
        self.assertTrue(all(len(s) == size for s in hist['system']['cores']))
        self.assertTrue(all(len(v['rx']) == size for v in hist['system']['net'].values()))
        self.assertTrue(all(len(v['used']) == size for v in hist['system']['vol'].values()))
        self.assertTrue(all(all(len(x) == size for x in v.values())
                            for v in hist['system']['io'].values()))
        self.assertEqual(hist['containers'][0]['name'], 'web')
        self.assertAlmostEqual(hist['containers'][0]['avg_cpu'], 2.5, delta=0.01)

    def test_empty_history_is_safe(self):
        for key in ('1h', '14d'):
            hist = self.store.history(key)
            self.assertEqual(hist['system']['t'], [])
            self.assertEqual(hist['containers'], [])
            self.assertEqual(hist['probes'], [])

    def test_container_history(self):
        now = 1_800_000_000
        for i in range(10):
            ts = now - 600 + i * 60
            self.store.persist_containers(ts, [{'name': 'web', 'state': 'running',
                                                'cpu': i, 'mem': int(2e8 * i)}])
        data = self.store.container_history('web', now - 600, 60)
        self.assertEqual(len(data['t']), 10)
        self.assertEqual(data['cpu'][5], 5)
        self.assertEqual(data['summary']['name'], 'web')
        self.assertEqual(self.store.container_history('ghost', now - 600, 60)['t'], [])

    def test_prune_drops_expired_rows(self):
        now = int(time.time())
        old = now - collector.KEEP_MINUTES - 7200
        self.store.push(self.sample(old), 'test')
        self.store.rollup('test', old // 60 * 60)
        self.store.persist_containers(old, [{'name': 'old', 'state': 'running', 'cpu': 1.0, 'mem': 1}])
        self.store.prune()
        with collector.connect(self.db) as c:
            self.assertEqual(c.execute('SELECT COUNT(*) FROM samples').fetchone()[0], 0)
            self.assertEqual(c.execute('SELECT COUNT(*) FROM containers').fetchone()[0], 0)


class ProberTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = collector.Store(Path(self.tmp.name) / 'm.db')
        self.prober = collector.Prober(self.store)

    def tearDown(self):
        self.tmp.cleanup()

    def test_paused_targets_keep_history_but_skip_round_and_summary(self):
        self.prober.set_targets([
            {'key': 'paused', 'name': 'Paused', 'url': 'https://paused.example/'},
            {'key': 'active', 'name': 'Active', 'url': 'https://active.example/'},
        ])
        with collector.connect(self.store.path) as c:
            c.execute("INSERT INTO probes (key, ts, ok, ms, code) VALUES ('paused', 1, 1, 25, 200)")
        self.store.path.with_name('paused-probes.json').write_text(json.dumps({'keys': ['paused']}))
        with patch.object(self.prober, 'probe_once', return_value={'ok': True, 'ms': 10, 'code': 200}) as probe:
            self.prober.probe_round()
        self.assertEqual(len(probe.call_args_list), 1)
        self.assertEqual(probe.call_args.args[0], 'https://active.example/')
        self.assertEqual({x['key'] for x in self.store.probe_summary(0)}, {'active'})
        with collector.connect(self.store.path) as c:
            self.assertEqual(c.execute("SELECT ts FROM probes WHERE key='paused'").fetchall(), [(1,)])

    def test_targets_validation_and_dedupe(self):
        count = self.prober.set_targets([
            {'key': 'k1', 'name': 'Ok', 'url': 'http://10.0.1.2:4533/'},
            {'name': 'NoScheme', 'url': 'ftp://bad/'},
            {'name': 'Dup', 'url': 'http://10.0.1.2:4533/x', 'key': 'k1'},
            {'name': 'NoUrl'},
        ])
        self.assertEqual(count, 1)
        self.assertEqual(self.prober.list_targets()[0][0], 'k1')
        self.prober.set_targets([{'name': 'Hashed', 'url': 'https://a.example/'}])
        self.assertTrue(self.prober.list_targets()[0][0].startswith('u'))

    def test_probe_once_against_local_server(self):
        class Stub(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                body = b'hello'
                self.send_response({'/missing': 404, '/private': 401}.get(self.path, 200))
                self.send_header('Content-Length', str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass

        server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), Stub)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            port = server.server_address[1]
            result = self.prober.probe_once(f'http://127.0.0.1:{port}/health')
            self.assertTrue(result['ok'])
            self.assertEqual(result['code'], 200)
            self.assertGreaterEqual(result['ms'], 0)
            for endpoint, code, reachable in (('/missing',404,False),('/private',401,True)):
                result = self.prober.probe_once(f'http://127.0.0.1:{port}{endpoint}')
                self.assertEqual((result['code'], result['ok']), (code, reachable))
            down = self.prober.probe_once('http://127.0.0.1:1/nope')
            self.assertFalse(down['ok'])
            self.assertIsNone(down['code'])
        finally:
            server.shutdown()
            server.server_close()


    def test_probe_handles_bracketed_ipv6_and_invalid_ports(self):
        with patch.object(collector, 'PROBE_VIA', ''), patch.object(http.client, 'HTTPConnection') as connect:
            connect.return_value.getresponse.return_value.status = 200
            self.assertTrue(self.prober.probe_once('http://[::1]:8080/health')['ok'])
            connect.assert_called_once_with('::1', port=8080, timeout=collector.PROBE_TIMEOUT)
            self.assertFalse(self.prober.probe_once('http://[::1]:99999/health')['ok'])

    def test_probe_via_keeps_host_header(self):
        seen = {}

        class Stub(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                seen['host'] = self.headers.get('Host')
                seen['path'] = self.path
                body = b'ok'
                self.send_response(200)
                self.send_header('Content-Length', str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass

        server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), Stub)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            port = server.server_address[1]
            with patch.object(collector, 'PROBE_VIA', f'http://127.0.0.1:{port}'):
                result = self.prober.probe_once('http://portal.example.test:8443/nav?q=1')
            self.assertTrue(result['ok'])
            self.assertEqual(seen['host'], 'portal.example.test:8443')
            self.assertEqual(seen['path'], '/nav?q=1')
        finally:
            server.shutdown()
            server.server_close()


MAC_REPORT = """ 2:20  up 23:34, 1 user, load averages: 2.31 2.15 1.98
---TOP
Processes: 624 total, 3 running, 621 sleeping, 0 threads
CPU usage: 5.14% user, 6.20% sys, 88.66% idle
CPU usage: 11.11% user, 9.09% sys, 79.80% idle
PhysMem: 12G used (2727M wired, 3319M compressor), 3874M unused.
---DF
Filesystem      1024-blocks      Used Available Capacity iused ifree %iused  Mounted on
/dev/disk3s1s1     470041856  98367488 356008128    22%  1001   511    0%   /
---NET
Name       Mtu   Network       Address            Ipkts Ierrs     Ibytes    Opkts Oerrs     Obytes  Coll
lo0        16384 <Link#1>                       12345    0  220375743    12345    0  220375743     0
en0        1500  <Link#12>   aa:bb:cc:dd:ee:ff   98765    0 60353195809    54321    0 57477542104     0
utun3      1380  <Link#20>                       1234    0       8600     1234    0       8600     0
---ID
NoraMac
27.0.1
27.0.0
arm64
"""

OPENWRT_REPORT = """---STAT
cpu  100 0 100 700 0 0 0 0 0 0
cpu0 50 0 50 350 0 0 0 0 0 0
cpu1 50 0 50 350 0 0 0 0 0 0
cpu2 50 0 50 350 0 0 0 0 0 0
cpu3 50 0 50 350 0 0 0 0 0 0
intr 12345 0
ctxt 987654
btime 1700000000
processes 12345
procs_running 2
procs_blocked 0
---LOAD
1.20 0.85 0.60 2/214 4567
---MEM
MemTotal:        2048000 kB
MemFree:          512000 kB
MemAvailable:    1024000 kB
Buffers:           64000 kB
Cached:           256000 kB
SwapTotal:             0 kB
SwapFree:              0 kB
---NET
Inter-|   Receive                                                |  Transmit
 face |bytes    packets errs drop fifo frame compressed multicast|bytes    packets errs drop fifo colls carrier compressed
    lo: 2203757  12345    0    0    0     0          0         0  2203757  12345    0    0    0     0       0          0
br-lan: 603531958  456789    0    0    0     0          0         0 574775421  345678    0    0    0     0       0          0
pppoe-wan: 57477542  123456    0    0    0     0          0         0 60353195  234567    0    0    0     0       0          0
---UP
84840.25 160000.11
---TEMP
52000
48500
---CONN
8123
16384
---DHCP
2
---LEASES
1793900000 aa:bb:cc:00:00:01 10.0.1.50 NoraMac 01:aa:bb:cc:00:00:01
1793900100 aa:bb:cc:00:00:02 10.0.1.51 living-room-robot *
100 aa:bb:cc:00:00:03 10.0.1.52 expired-host *
---NEIGH
10.0.1.1 dev br-lan lladdr aa:bb:cc:00:00:09 REACHABLE
10.0.1.8 dev br-lan lladdr aa:bb:cc:00:00:01 REACHABLE
10.0.1.60 dev br-lan lladdr aa:bb:cc:00:00:0a STALE
10.0.1.99 dev br-lan  FAILED
fe80::1 dev br-lan lladdr aa:bb:cc:00:00:09 STALE
---WAN
{
\t"up": true,
\t"pending": false,
\t"uptime": 84840,
\t"proto": "pppoe",
\t"device": "pppoe-wan",
\t"ipv4-address": [
\t\t{
\t\t\t"address": "60.177.124.16",
\t\t\t"mask": 32
\t\t}
\t]
}
---WIFI
---FIREWALL
firewall.cfg01dc25.default='defaults'
firewall.@redirect[0]=redirect
firewall.@redirect[0].name='HTTPS-8443'
firewall.@redirect[0].target='DNAT'
firewall.@redirect[0].src='wan'
firewall.@redirect[0].proto='tcp udp'
firewall.@redirect[0].src_dport='8443'
firewall.@redirect[0].dest_ip='10.0.1.2'
firewall.@redirect[0].dest_port='8443'
firewall.@redirect[1]=redirect
firewall.@redirect[1].name='qbit'
firewall.@redirect[1].target='DNAT'
firewall.@redirect[1].src='wan'
firewall.@redirect[1].src_dport='51413'
firewall.@redirect[1].dest_ip='10.0.1.2'
firewall.@redirect[1].dest_port='51413'
firewall.@zone[0]=zone
firewall.@zone[0].name='wan'
---BOARD
{
\t"kernel": "6.6.110",
\t"hostname": "R6S",
\t"model": "FriendlyElec NanoPi R6S",
\t"board_name": "friendlyarm,nanopi-r6s",
\t"release": {
\t\t"distribution": "ImmortalWrt",
\t\t"version": "24.10.4",
\t\t"revision": "r28427",
\t\t"target": "rockchip/armv8",
\t\t"description": "ImmortalWrt 24.10.4 r28427"
\t}
}
"""


class RemoteParserTests(unittest.TestCase):
    def test_parse_mac_report(self):
        sample = collector.parse_mac_report(MAC_REPORT)
        # The second top sample wins (first is since-boot).
        self.assertAlmostEqual(sample['cpu'], 20.2, delta=0.2)
        mem = sample['mem']
        self.assertEqual(mem['total'], 12 * 1024 ** 3 + 3874 * 1024 ** 2)
        self.assertEqual(mem['used'], 12 * 1024 ** 3)
        self.assertEqual(mem['available'], 3874 * 1024 ** 2)
        self.assertEqual(sample['load']['avg'], [2.31, 2.15, 1.98])
        self.assertEqual(sample['processes'], 624)
        self.assertEqual(sample['uptime'], 23 * 3600 + 34 * 60)
        self.assertIn('/', sample['vol'])
        self.assertEqual(sample['vol']['/']['fstype'], 'apfs')
        counters = sample['_net_counters']
        self.assertEqual(sorted(counters), ['en0'])
        self.assertEqual(counters['en0']['rx_bytes'], 60353195809.0)
        self.assertEqual(sample['_identity']['hostname'], 'NoraMac')
        self.assertEqual(sample['_identity']['arch'], 'arm64')

    def test_parse_openwrt_report(self):
        with patch.object(collector, 'time') as fake_time:
            fake_time.time.return_value = 1793899000
            fake_time.monotonic = collector.time.monotonic
            sample = collector.parse_openwrt_report(OPENWRT_REPORT)
        self.assertIsNone(sample['cpu'])  # counters for the next delta round
        self.assertEqual(len(sample['_cpu_counters'][1]), 4)
        self.assertEqual(sample['load']['avg'], [1.2, 0.85, 0.6])
        self.assertEqual(sample['mem']['total'], 2048000 * 1024)
        self.assertEqual(sample['mem']['available'], 1024000 * 1024)
        self.assertEqual(sample['uptime'], 84840)
        self.assertEqual(sample['temp'], {'soc': 52.0})
        self.assertEqual(sample['conntrack'], {'count': 8123, 'max': 16384})
        self.assertEqual(sample['dhcp_leases'], 2)
        self.assertEqual(sorted(sample['_net_counters']), ['br-lan', 'pppoe-wan'])
        self.assertEqual(sample['wan']['ip'], '60.177.124.16')
        self.assertTrue(sample['wan']['up'])
        self.assertEqual(sample['firmware'], 'ImmortalWrt 24.10.4 r28427')
        self.assertEqual(sample['model'], 'FriendlyElec NanoPi R6S')
        hosts = {one['ip']: one for one in sample['lan_hosts'] if one['ip']}
        self.assertEqual(hosts['10.0.1.50']['name'], 'NoraMac')
        self.assertEqual(hosts['10.0.1.50']['source'], 'dhcp')
        # static IP seen only in ARP still shows up
        self.assertEqual(hosts['10.0.1.60']['source'], 'arp')
        self.assertNotIn('10.0.1.99', hosts)  # FAILED neighbour entries are noise
        forwards = sample['port_forwards']
        self.assertEqual(len(forwards), 2)
        self.assertEqual(forwards[0]['name'], 'HTTPS-8443')
        self.assertEqual(forwards[0]['dest_ip'], '10.0.1.2')
        self.assertEqual(forwards[1]['src_port'], '51413')

    def test_human_bytes_and_uptime(self):
        self.assertEqual(collector.human_bytes('12G'), 12 * 1024 ** 3)
        self.assertEqual(collector.human_bytes('3874M'), 3874 * 1024 ** 2)
        self.assertIsNone(collector.human_bytes('abc'))
        self.assertEqual(collector.parse_uptime_text('up 3 days, 4:12, 1 user, load averages: 1 2 3'),
                         3 * 86400 + 4 * 3600 + 12 * 60)
        self.assertEqual(collector.parse_uptime_text('up 5 mins, 1 user, load averages: 1 2 3'), 300)
        self.assertEqual(collector.parse_uptime_text('up 23:34, 1 user, load averages: 1 2 3'),
                         23 * 3600 + 34 * 60)


class DeviceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Path(self.tmp.name) / 'm.db'
        self.store = collector.Store(self.db)

    def tearDown(self):
        self.tmp.cleanup()

    def test_history_is_device_scoped(self):
        now = 1_800_000_000
        base = now - 600
        for i in range(6):
            ts = base + i * 60
            self.store.push(self.store_sample(ts), 'Altair')
            self.store.push(self.store_sample(ts, cpu=50.0), 'NoraMac')
            self.store.rollup('Altair', ts)
            self.store.rollup('NoraMac', ts)
        nas = self.store.history('1h', 'Altair', extras=False)
        mac = self.store.history('1h', 'NoraMac', extras=False)
        self.assertTrue(nas['system']['t'])
        self.assertTrue(all(value < 20 for value in nas['system']['cpu'] if value is not None))
        self.assertTrue(all(value > 40 for value in mac['system']['cpu'] if value is not None))
        self.assertEqual(nas['containers'], [])
        self.assertEqual(nas['probes'], [])
        tail_nas = self.store.tail(10, 'Altair')
        tail_mac = self.store.tail(10, 'NoraMac')
        self.assertEqual(tail_nas[0]['cpu'], 10.0)
        self.assertEqual(tail_mac[0]['cpu'], 50.0)

    @staticmethod
    def store_sample(ts, cpu=10.0):
        return {'t': ts, 'cpu': cpu, 'cores': None, 'mem': None, 'load': None,
                'uptime': 10, 'net': None, 'net_primary': None, 'io': None,
                'vol': None, 'temp': None, 'docker': None, 'docker_error': None}

    def test_load_devices_config(self):
        config_file = Path(self.tmp.name) / 'devices.json'
        config_file.write_text(json.dumps({'devices': [
            {'name': 'Altair', 'kind': 'nas', 'role': 'NAS'},
            {'name': 'NoraMac', 'kind': 'mac', 'host': 'nora@10.0.1.8', 'role': 'Mac mini', 'interval': 15},
            {'name': 'R6S', 'kind': 'openwrt', 'host': 'root@10.0.1.1', 'role': 'Router', 'interval': 20},
            {'name': 'bad', 'kind': 'typo', 'host': 'x'},
            {'name': '', 'kind': 'mac', 'host': 'y'},
        ]}))
        with patch.object(collector, 'DEVICES_FILE', config_file):
            config = collector.load_devices_config()
        self.assertEqual([one['name'] for one in config], ['Altair', 'NoraMac', 'R6S'])
        with patch.object(collector, 'DEVICES_FILE', Path(self.tmp.name) / 'missing.json'):
            self.assertEqual(collector.load_devices_config(), [])

    def test_device_manager_meta(self):
        manager = collector.DeviceManager('Altair')
        manager.reload()
        meta = manager.meta()
        self.assertEqual(meta[0]['name'], 'Altair')
        self.assertEqual(meta[0]['kind'], 'nas')
        self.assertIs(manager.get('Altair')['sampler'], manager.get('Altair')['sampler'])
        self.assertIsNone(manager.get('Ghost'))


class CollectorApiTests(unittest.TestCase):
    @staticmethod
    def sample(ts):
        return {'t': ts, 'cpu': 5.0, 'cores': [[5.0]], 'mem': None, 'load': None, 'uptime': 10,
                'net': None, 'net_primary': None, 'io': None, 'vol': None, 'temp': None,
                'docker': None, 'docker_error': None}

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        previous = collector.COLLECTOR_TOKEN
        self.addCleanup(setattr, collector, 'COLLECTOR_TOKEN', previous)
        collector.COLLECTOR_TOKEN = 'test-token'
        self.db = Path(self.tmp.name) / 'm.db'
        collector.STORE = collector.Store(self.db)
        collector.SAMPLER = collector.Sampler('altair')
        collector.PROBES = collector.Prober(collector.STORE)
        collector.DEVICES = collector.DeviceManager('altair', collector.SAMPLER)
        collector.INFO = {'hostname': 'altair', 'os': 'TestOS', 'kernel': '1.0'}
        self.server = collector.ThreadingHTTPServer(('127.0.0.1', 0), collector.Handler)
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.tmp.cleanup()

    def request(self, method, path, body=None, token='test-token'):
        connection = http.client.HTTPConnection('127.0.0.1', self.port, timeout=10)
        headers = {'Content-Type': 'application/json'} if body is not None else {}
        if token is not None:
            headers['Authorization'] = 'Bearer ' + token
        connection.request(method, path, body=json.dumps(body).encode() if body is not None else None,
                           headers=headers)
        response = connection.getresponse()
        raw = response.read()
        connection.close()
        return response.status, json.loads(raw) if raw else {}

    def test_observation_and_write_endpoints_require_portal_credential(self):
        self.assertEqual(self.request('GET', '/health', token=None)[0], 200)
        self.assertEqual(self.request('GET', '/ready')[0], 200)
        for method,path in (('GET','/snapshot'),('HEAD','/history'),('PUT','/targets'),
                            ('PUT','/vpses'),('POST','/vpses/test')):
            with self.subTest(method=method,path=path):
                body = {} if method in ('PUT','POST') else None
                self.assertEqual(self.request(method,path,body,token=None)[0],401)
                self.assertEqual(self.request(method,path,body,token='wrong')[0],401)
        collector.COLLECTOR_TOKEN = ''
        self.assertEqual(self.request('GET','/snapshot',token=None)[0],401)

    def test_health_snapshot_history_targets(self):
        status, body = self.request('GET', '/health')
        self.assertEqual(status, 200)
        self.assertTrue(body['ok'])
        status, body = self.request('GET', '/snapshot')
        self.assertEqual(status, 200)
        self.assertIn('sample', body)
        self.assertEqual(body['info']['hostname'], 'altair')
        status, body = self.request('GET', '/history?range=1h')
        self.assertEqual(status, 200)
        self.assertEqual(body['range'], '1h')
        status, _ = self.request('GET', '/history?range=2h')
        self.assertEqual(status, 400)
        status, body = self.request('PUT', '/targets', {'targets': [{'name': 'A', 'url': 'http://x/'}]})
        self.assertEqual(status, 200)
        self.assertEqual(body['count'], 1)
        status, body = self.request('GET', '/history?range=24h')
        self.assertEqual(body['probes'][0]['name'], 'A')
        status, _ = self.request('GET', '/nope')
        self.assertEqual(status, 404)

    def test_snapshot_serves_last_collected_sample(self):
        ts = 1_900_000_000
        sample = self.sample(ts)
        container = {'id': 'abc', 'name': 'web', 'image': 'nginx', 'state': 'running',
                     'status': 'Up', 'cpu': 1.0, 'mem': 100}
        collector.STORE.push(sample, 'altair')
        collector.SAMPLER.last = (sample, [container])
        status, body = self.request('GET', '/snapshot')
        self.assertEqual(status, 200)
        self.assertEqual(body['sample']['t'], ts)
        self.assertEqual(body['containers'][0]['name'], 'web')
        self.assertEqual(body['tail']['t'], [ts])



VPS_REPORT = """---STAT
cpu  100 0 100 700 0 0 0 0 0 0
cpu0 50 0 50 350 0 0 0 0 0 0
cpu1 50 0 50 350 0 0 0 0 0 0
intr 12345 0
---LOAD
0.42 0.35 0.30 1/214 4567
---MEM
MemTotal:        1924092 kB
MemFree:          211068 kB
MemAvailable:    1214712 kB
Buffers:          112340 kB
Cached:           731212 kB
SwapTotal:             0 kB
SwapFree:              0 kB
---NET
Inter-|   Receive                                                |  Transmit
 face |bytes    packets errs drop fifo frame compressed multicast|bytes    packets errs drop fifo colls carrier compressed
    lo: 2203757  12345    0    0    0     0          0         0  2203757  12345    0    0    0     0       0          0
   eth0: 603531958  456789    0    0    0     0          0         0 574775421  345678    0    0    0     0       0          0
  veth9a1b2c: 100 1 0 0 0 0 0 0 200 2 0 0 0 0 0 0
---UP
84840.25 160000.11
---DISK
   8       0 vda 100 0 200 0 5 0 100 0 0 1000 0 0 0 0 0 0
   8       1 vda1 50 0 100 0 2 0 40 0 0 500 0 0 0 0 0 0
---DF
Filesystem     1024-blocks    Used Available Capacity Mounted on
/dev/vda1          41152812 7123456  31922060    19% /
overlay
---TEMP
---CONN
2210
65536
---OS
vps-hka
6.8.0-147-generic
x86_64
Ubuntu 24.04 LTS
"""


class VpsParserTests(unittest.TestCase):
    def test_parse_vps_report(self):
        sample = collector.parse_vps_report(VPS_REPORT)
        self.assertIsNone(sample['cpu'])  # counter deltas arrive next round
        self.assertEqual(len(sample['_cpu_counters'][1]), 2)
        self.assertEqual(sample['load']['avg'], [0.42, 0.35, 0.3])
        self.assertEqual(sample['mem']['total'], 1924092 * 1024)
        self.assertEqual(sample['mem']['available'], 1214712 * 1024)
        self.assertEqual(sample['uptime'], 84840)
        self.assertEqual(sample['conntrack'], {'count': 2210, 'max': 65536})
        self.assertEqual(sorted(sample['_net_counters']), ['eth0'])
        self.assertEqual(sample['_net_counters']['eth0']['rx_bytes'], 603531958.0)
        self.assertEqual(sample['_io_counters']['vda']['read_sectors'], 200.0)
        self.assertNotIn('vda1', sample['_io_counters'])
        vol = sample['vol']['/']
        self.assertEqual(vol['total'], 41152812 * 1024)
        self.assertEqual(vol['used'], 7123456 * 1024)
        self.assertEqual(vol['free'], 31922060 * 1024)
        self.assertEqual(vol['fstype'], 'overlay')
        self.assertEqual(vol['device'], '/dev/vda1')
        self.assertEqual(sample['_identity']['hostname'], 'vps-hka')
        self.assertEqual(sample['_identity']['kernel'], '6.8.0-147-generic')
        self.assertEqual(sample['_identity']['arch'], 'x86_64')
        self.assertEqual(sample['_identity']['os'], 'Ubuntu 24.04 LTS')

    def test_parse_vps_report_degrades_on_garbage(self):
        sample = collector.parse_vps_report('---STAT\nbroken\n---MEM\ngarbage\n')
        self.assertIsNone(sample['_cpu_counters'][0])
        self.assertIsNone(sample['mem'])
        self.assertIsNone(sample['load'])
        self.assertIsNone(sample['_net_counters'])
        self.assertNotIn('_identity', sample)


class VpsStoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        base = Path(self.tmp.name)
        self.vps_file = base / 'collector' / 'vpses.json'
        self.keys_dir = base / 'collector' / 'vpskeys'
        self.vps_file.parent.mkdir(parents=True)
        self.good_key = ('-----BEGIN OPENSSH PRIVATE KEY-----\n'
                         'b3BlbnNzaC1rZXktdjEAAAAA\n'
                         '-----END OPENSSH PRIVATE KEY-----\n')

    def tearDown(self):
        self.tmp.cleanup()

    def row(self, **overrides):
        base = {'id': 1, 'name': 'hka', 'host': '103.38.83.78', 'port': 22,
                'username': 'root', 'interval': 60, 'enabled': True,
                'role': '香港', 'privateKey': self.good_key, 'keyfile': ''}
        base.update(overrides)
        return base

    def test_normalize_and_store(self):
        rows = [self.row(), self.row(id=2, name='ecs', host='116.62.189.89', privateKey='', keyfile='')]
        with patch.object(collector, 'VPS_FILE', self.vps_file), \
             patch.object(collector, 'VPS_KEYS_DIR', self.keys_dir):
            count = collector.store_vpses(rows)
            self.assertEqual(count, 2)
            manifest = collector.load_vps_manifest()
            self.assertEqual([one['name'] for one in manifest], ['hka', 'ecs'])
            self.assertEqual(manifest[0]['keyfile'], str(self.keys_dir / '1.key'))
            key_file = self.keys_dir / '1.key'
            self.assertTrue(key_file.is_file())
            self.assertEqual(key_file.read_bytes().decode(), self.good_key)
            self.assertEqual(key_file.stat().st_mode & 0o777, 0o600)
            self.assertEqual(manifest[1]['keyfile'], '')  # no key material yet
            configs = collector.load_vps_config()
            self.assertEqual([one['name'] for one in configs], ['hka'])
            self.assertEqual(configs[0]['port'], 22)
            self.assertEqual(configs[0]['keyfile'], str(self.keys_dir / '1.key'))

    def test_store_updates_keys_and_removes_orphans(self):
        with patch.object(collector, 'VPS_FILE', self.vps_file), \
             patch.object(collector, 'VPS_KEYS_DIR', self.keys_dir):
            collector.store_vpses([self.row()])
            rotated = self.good_key.replace('b3BlbnNzaC1rZXktdjEAAAAA', 'cm90YXRlZC1rZXktY29udGVudA')
            collector.store_vpses([self.row(privateKey=rotated)])
            self.assertEqual((self.keys_dir / '1.key').read_text(), rotated)
            self.assertEqual([one['privateKey'] for one in collector.load_vps_manifest()],
                             [rotated])
            # Deleting the row removes its key file and updates the manifest.
            collector.store_vpses([])
            self.assertEqual(list(self.keys_dir.glob('*.key')), [])
            self.assertEqual(collector.load_vps_manifest(), [])
            self.assertEqual(collector.load_vps_config(), [])

    def test_normalize_rejects_bad_rows(self):
        cases = [
            ({'id': 'x'}, 'bad id'),
            ({'id': 1, 'name': 'bad name!'}, 'bad name'),
            ({'id': 1, 'name': 'hka', 'host': ''}, 'bad host'),
            ({'id': 1, 'name': 'hka', 'host': 'h host'}, 'bad host'),
            ({'id': 1, 'name': 'hka', 'host': 'h', 'username': 'r oot'}, 'bad username'),
            ({'id': 1, 'name': 'hka', 'host': 'h', 'port': 70000}, 'bad port'),
            ({'id': 1, 'name': 'hka', 'host': 'h', 'interval': 1}, None),  # clamped, not rejected
            ({'id': 1, 'name': 'hka', 'host': 'h', 'privateKey': 'junk'}, 'bad private key'),
            ({'id': 1, 'name': 'hka', 'host': 'h', 'keyfile': '../etc/passwd'}, 'bad keyfile'),
        ]
        for overrides, expected in cases:
            with self.subTest(overrides=overrides):
                if expected is None:
                    row = collector.normalize_vps_row(self.row(**overrides))
                    self.assertEqual(row['interval'], 15)
                else:
                    with self.assertRaises(ValueError) as ctx:
                        collector.normalize_vps_row(self.row(**overrides))
                    self.assertIn(expected, str(ctx.exception))

    def test_probe_rejects_bad_key_without_ssh(self):
        with patch.object(collector, 'VPS_KEYS_DIR', self.keys_dir):
            result = collector.vps_ssh_probe(self.row(privateKey='not a key'))
        self.assertFalse(result['ok'])
        self.assertIn('私钥', result['error'])
        result = collector.vps_ssh_probe(self.row(privateKey=''))
        self.assertFalse(result['ok'])
        self.assertIn('私钥', result['error'])


class VpsDeviceManagerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        base = Path(self.tmp.name)
        self.devices_file = base / 'devices.json'
        self.vps_file = base / 'collector' / 'vpses.json'
        self.vps_file.parent.mkdir(parents=True)
        self.key = ('-----BEGIN OPENSSH PRIVATE KEY-----\n'
                    'b3BlbnNzaC1rZXktdjEAAAAA\n'
                    '-----END OPENSSH PRIVATE KEY-----\n')

    def tearDown(self):
        self.tmp.cleanup()

    def write_vpses(self, rows):
        self.vps_file.write_text(json.dumps({'version': 1, 'vpses': rows}))

    def vps_row(self, name='hka', host='103.38.83.78'):
        keyfile = str(self.vps_file.parent / 'vpskeys' / '1.key')
        return {'id': 1, 'name': name, 'host': host, 'port': 22, 'username': 'root',
                'interval': 30, 'enabled': True, 'role': '', 'keyfile': keyfile,
                'privateKey': self.key}

    def test_reload_creates_updates_and_retires(self):
        manager = collector.DeviceManager('altair')
        with patch.object(collector, 'DEVICES_FILE', self.devices_file), \
             patch.object(collector, 'VPS_FILE', self.vps_file), \
             patch.object(collector, 'VPS_KEYS_DIR', self.vps_file.parent / 'vpskeys'), \
             patch.object(collector, 'ssh_run', lambda *a, **k: ''):
            self.write_vpses([self.vps_row()])
            manager.reload()
            self.assertIn('hka', manager.entries)
            entry = manager.entries['hka']
            self.assertEqual(entry['sampler'].kind, 'vps')
            self.assertEqual(entry['sampler'].interval, 30)
            self.assertTrue(entry['sampler'].active)
            # Interval-only change keeps the sampler alive.
            self.write_vpses([dict(self.vps_row(), interval=45)])
            manager.reload()
            self.assertIs(manager.entries['hka']['sampler'], entry['sampler'])
            self.assertEqual(entry['sampler'].interval, 45)
            # Host change recreates the sampler and retires the old thread.
            self.write_vpses([dict(self.vps_row(), host='103.38.83.79')])
            manager.reload()
            self.assertIsNot(manager.entries['hka']['sampler'], entry['sampler'])
            self.assertFalse(entry['sampler'].active)
            # Removing the row retires the poller.
            self.write_vpses([])
            manager.reload()
            self.assertNotIn('hka', manager.entries)
            self.assertFalse(entry['sampler'].active)
            # A disabled row never polls.
            self.write_vpses([dict(self.vps_row(), enabled=False)])
            manager.reload()
            self.assertNotIn('hka', manager.entries)

    def test_name_collision_with_lan_device_wins_for_devices_json(self):
        manager = collector.DeviceManager('altair')
        self.devices_file.write_text(json.dumps({'devices': [
            {'name': 'hka', 'kind': 'mac', 'host': 'nora@10.0.1.8', 'role': 'Mac', 'interval': 15}]}))
        with patch.object(collector, 'DEVICES_FILE', self.devices_file), \
             patch.object(collector, 'VPS_FILE', self.vps_file), \
             patch.object(collector, 'ssh_run', lambda *a, **k: ''):
            self.write_vpses([self.vps_row(name='hka')])
            manager.reload()
            self.assertEqual(manager.entries['hka']['sampler'].kind, 'mac')


if __name__ == '__main__':
    unittest.main()
