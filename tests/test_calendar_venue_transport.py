"""DCE/GFEX recovery is transport-only. Never authorize another source."""
import io
import socket
import ssl
import sys
import unittest
from pathlib import Path
from unittest.mock import patch, MagicMock
from urllib.error import URLError, HTTPError

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'tools'))
import calendar_sync as sync
import calendar_venue_transport as venue
from calendar_automation import fetch_retry
from calendar_adapters import parse_venue_notice, check_china_schedule
from test_calendar_futures_2027 import CN, NOTICES, body


class VenueTransport(unittest.TestCase):
    def setUp(self):
        self.info = {}
        self.url = NOTICES['DCE']['url']
        self.client = self.mock('calendar_venue_transport.subprocess.Popen')
        self.http = self.mock('calendar_sync.urllib.request.build_opener').return_value.open
        self.http.side_effect = URLError(ConnectionResetError(104,'private'))
        self.delays = []
        self.mock('calendar_venue_transport.fetch_retry').side_effect = (
            lambda f,u: fetch_retry(f,u,pause=self.delays.append))

    def mock(self,path):
        ctx = patch(path)
        self.addCleanup(ctx.stop)
        return ctx.start()

    def respond(self,raw,status=200,code=0):
        proc = MagicMock()
        self.client.return_value.__enter__.return_value = proc
        proc.stdout = io.BytesIO(raw+f'\n{status:03d} 0.020000 0.000000'.encode())
        proc.wait.return_value = code

    def read(self):
        return sync.registered_transfer(sync.source_get,self.url,self.info)

    def test_last_attempt_accepts_only_original_registered_url_and_verified_facts(self):
        for key in ('DCE','GFEX'):
            self.url = NOTICES[key]['url']
            expected = body(key).encode()
            self.respond(expected)
            raw,tries = self.read()
            self.assertEqual((expected,3),(raw,tries))
            records,nights = parse_venue_notice(CN,key,self.url,sync.source_text(raw))
            check_china_schedule('2027',records['2027'],nights,key)
            args = self.client.call_args.args[0]
            self.assertEqual(['curl','--disable'],args[:2])
            self.assertEqual(['--url',self.url],args[-2:])
            self.assertEqual('=https',args[args.index('--proto')+1])
            self.assertEqual('15',args[args.index('--max-time')+1])
            self.assertEqual('2000000',args[args.index('--max-filesize')+1])
            self.assertFalse({'--insecure','-k','--location','-L','--retry'} & set(args))
            self.assertEqual(['urllib','urllib','curl'],[a['client'] for a in self.info['transport']])
            self.assertNotIn('private',str(self.info))
        self.assertEqual([.25,.5]*2,self.delays)
        self.assertEqual(4,self.http.call_count)
        self.assertEqual(2,self.client.call_count)

    def test_unregistered_or_altered_domains_are_rejected_before_network(self):
        for bad in ('http://www.dce.com.cn/', 'https://www.gfex.com.cn/other',
                    'https://www.gfex.com.cn.invalid/', 'https://www.dce.com.cn@invalid/'):
            with self.assertRaises(ValueError):
                sync.source_get(bad,recovery={})
        self.client.assert_not_called()
        self.http.assert_not_called()

    def test_http_denials_never_change_transport(self):
        for status in (403,412,429,503):
            self.http.reset_mock()
            self.http.side_effect = HTTPError(self.url,status,'denied',{},None)
            with self.assertRaises(HTTPError):
                self.read()
            self.assertEqual(1 if status in (403,412) else 3,self.http.call_count)
        self.client.assert_not_called()

    def test_certificate_or_dns_failure_does_not_switch_clients(self):
        for err,stage in ((ssl.SSLCertVerificationError(1,'private'),'certificate'),
                          (socket.gaierror(-2,'private'),'dns'),(ssl.SSLError('private'),'tls')):
            self.http.side_effect = URLError(err)
            with self.assertRaises(URLError):
                self.read()
            self.assertEqual([stage]*3,[a['stage'] for a in self.info['transport']])
            self.assertNotIn('private',str(self.info))
        self.client.assert_not_called()

    def test_redirect_denial_partial_or_oversized_response_never_reaches_parser(self):
        for data,status,code in ((b'x',302,0),(b'x',403,0),(b'x',206,0),
                                 (b'',200,0),(b'x'*2000001,200,0),(b'x',200,60),(b'x',200,28)):
            self.respond(data,status,code)
            with self.assertRaises((ValueError,URLError)):
                self.read()
        self.assertEqual('timeout',self.info['transport'][-1]['stage'])
        self.assertFalse(self.info['transport'][-1]['tlsConnected'])

    def test_unchanged_fetch_for_other_venues_and_offline_tests(self):
        with patch.object(sync,'fetch_retry',return_value=(b'other',1)) as plain:
            self.url = NOTICES['CZCE']['url']
            self.assertEqual((b'other',1),self.read())
            sync.registered_transfer(lambda u:b'mock',NOTICES['DCE']['url'],self.info)
            self.assertEqual(2,plain.call_count)
        self.assertEqual({},self.info)
        self.client.assert_not_called()

    def test_bad_received_document_does_not_retry_or_repair_identity(self):
        self.http.side_effect = None
        reply = self.http.return_value.__enter__.return_value
        reply.geturl.return_value = self.url
        reply.read.return_value = b'invalid'
        raw,count = self.read()
        with self.assertRaises(ValueError):
            parse_venue_notice(CN,'DCE',self.url,sync.source_text(raw))
        self.assertEqual(1,count)
        self.client.assert_not_called()
