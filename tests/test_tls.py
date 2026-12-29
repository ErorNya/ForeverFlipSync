"""HTTPS falls back to a second fully checked connection, and a refused certificate is explained."""

__import__('_setup')  # this repository and the addon's test helpers on the path
import io
import re
import ssl
import time
import unittest
import urllib.error
import urllib.request
from unittest.mock import patch

import foreverflip_sync as helper
import tls


def refused(message='certificate has expired', code=10):
    error = ssl.SSLCertVerificationError(1, f'[SSL: CERTIFICATE_VERIFY_FAILED] certificate verify failed: {message}')
    error.verify_code, error.verify_message = code, message
    return error


class Answer(io.BytesIO):
    status = 200


class FakeHandler(tls.HTTPSHandler):
    """do_open as a script per connection name: an exception to raise, or the body to answer."""

    def __init__(self, script, probe=None):
        super().__init__(probe=probe or (lambda host, port: (time.time(), None)))
        self.script, self.tried = script, []

    def do_open(self, http_class, req, **kwargs):
        name = next(name for name, context in tls.layers() if context is kwargs['context'])
        self.tried.append(name)
        outcome = self.script[name]
        if isinstance(outcome, BaseException):
            raise urllib.error.URLError(outcome)
        return Answer(outcome)


LAYERS = [('bundled', ssl.create_default_context()), ('windows', ssl.create_default_context())]


@patch.object(tls, '_layers', LAYERS)
class Fallback(unittest.TestCase):
    def open(self, handler, url='https://raw.githubusercontent.com/x', data=None):
        return handler.https_open(urllib.request.Request(url, data=data))

    def test_first_connection_answers_without_trying_the_second(self):
        handler = FakeHandler({'bundled': b'ok', 'windows': refused()})
        self.assertEqual(self.open(handler).read(), b'ok')
        self.assertEqual(handler.tried, ['bundled'])

    def test_a_refused_certificate_is_tried_with_windows_own_check(self):
        handler = FakeHandler({'bundled': refused(), 'windows': b'ok'})
        self.assertEqual(self.open(handler, data=b'{"a":1}').read(), b'ok')
        self.assertEqual(handler.tried, ['bundled', 'windows'])
        # Next time the one that worked goes first: no failing handshake per request.
        handler.tried.clear()
        self.open(handler)
        self.assertEqual(handler.tried, ['windows'])

    def test_other_connection_errors_are_not_retried(self):
        handler = FakeHandler({'bundled': ConnectionRefusedError(10061, 'refused'), 'windows': b'ok'})
        with self.assertRaises(urllib.error.URLError) as caught:
            self.open(handler)
        self.assertIsInstance(caught.exception.reason, ConnectionRefusedError)
        self.assertEqual(handler.tried, ['bundled'])

    def test_a_body_that_reads_once_is_not_sent_twice(self):
        handler = FakeHandler({'bundled': refused(), 'windows': b'ok'})
        with self.assertRaises(urllib.error.URLError):
            self.open(handler, data=io.BytesIO(b'stream'))
        self.assertEqual(handler.tried, ['bundled'])

    def test_both_refused_gives_a_plain_reason_that_existing_handlers_still_catch(self):
        handler = FakeHandler({'bundled': refused(), 'windows': refused()})
        with self.assertRaises(urllib.error.URLError) as caught, patch.object(tls, 'LINUX', False):
            self.open(handler)
        problem = caught.exception.reason
        self.assertIsInstance(problem, tls.CertificateProblem)
        self.assertIsInstance(problem, OSError)  # Sync's except (OSError, ...) clauses
        self.assertEqual(problem.verify_code, 10)
        text = helper.describe(caught.exception)
        self.assertTrue(text.startswith('no connection to GitHub (the certificate of raw.githubusercontent.com'))
        self.assertIn('certificate has expired', text)
        self.assertIn('Windows updates', text)


class Diagnosis(unittest.TestCase):
    NOW = 1_797_724_800  # 20 December 2026

    def diagnose(self, server_time, cert=None, error=None, linux=False):
        with patch.object(tls, 'LINUX', linux):
            return self.words(server_time, cert, error)

    def test_on_linux_the_advice_does_not_name_windows(self):
        antivirus = {'issuer': ((('organizationName', 'Corporate Proxy'),),)}
        for server_time, cert, expected in ((self.NOW - 400 * 86400, None, 'automatic time'),
                                            (self.NOW, antivirus, 'replaced by "Corporate Proxy"'),
                                            (self.NOW, None, 'ca-certificates')):
            text = self.diagnose(server_time, cert, linux=True)
            self.assertIn(expected, text)
            self.assertNotRegex(text, r'Windows|\.exe')

    def words(self, server_time, cert, error):
        return tls.diagnose('api.github.com', 443, error or refused(), lambda h, p: (server_time, cert), now=self.NOW)

    def test_a_wrong_clock_is_named_with_both_dates(self):
        text = self.diagnose(self.NOW - 400 * 86400)
        self.assertIn("this PC's clock says 20 December 2026", text)
        self.assertIn('the server says', text)
        self.assertIn('Set time automatically', text)

    def test_a_few_minutes_off_is_not_called_a_wrong_clock(self):
        self.assertNotIn('clock', self.diagnose(self.NOW + 600))

    def test_a_certificate_from_an_antivirus_is_named(self):
        cert = {'issuer': ((('countryName', 'RU'),), (('organizationName', 'AO Kaspersky Lab'),),
                           (('commonName', 'Kaspersky Anti-Virus Personal Root Certificate'),))}
        text = self.diagnose(self.NOW, cert)
        self.assertIn('replaced by "AO Kaspersky Lab"', text)
        self.assertIn('ForeverFlipSync.exe', text)

    def test_the_real_issuers_are_not_taken_for_an_antivirus(self):
        for issuer in ("Let's Encrypt", 'Sectigo Limited', 'DigiCert Inc'):
            cert = {'issuer': ((('organizationName', issuer),), (('commonName', 'X'),))}
            self.assertIn('could not be checked', self.diagnose(self.NOW, cert))

    def test_an_expired_certificate_of_a_real_issuer_is_the_server_side(self):
        cert = {'issuer': ((('organizationName', 'COMODO CA Limited'),),), 'notAfter': 'Apr 12 23:59:59 2015 GMT'}
        text = self.diagnose(self.NOW, cert)
        self.assertIn('expired on 12 April 2015', text)
        self.assertIn("server's side", text)

    def test_no_answer_to_the_probe_still_gives_the_openssl_reason(self):
        def offline(host, port):
            raise OSError('offline')
        text = tls.diagnose('api.github.com', 443, refused('unable to get local issuer certificate', 20), offline)
        self.assertIn('unable to get local issuer certificate', text)

    def test_the_probe_decodes_a_real_certificate(self):
        import certifi
        with open(certifi.where(), encoding='ascii') as stream:
            bundle = stream.read()
        found = re.search(r'# Label: "ISRG Root X1"\n.*?(-----BEGIN CERTIFICATE-----.*?-----END CERTIFICATE-----)',
                          bundle, re.S)
        assert found
        pem = found.group(1)
        cert = tls.decode(ssl.PEM_cert_to_DER_cert(pem))
        if cert is None:
            self.skipTest('this Python has no certificate decoder')
        self.assertEqual(tls.issuer_name(cert), 'Internet Security Research Group')


class Contexts(unittest.TestCase):
    def test_every_connection_checks_the_certificate_and_the_host(self):
        for name, context in tls.layers():
            self.assertTrue(tls.verified(context), name)

    def test_mozillas_roots_are_bundled(self):
        self.assertTrue(tls.bundled_roots())
        roots = {dict(item[0] for item in cert['subject']).get('commonName')
                 for cert in tls.bundled_context().get_ca_certs()}
        self.assertIn('ISRG Root X1', roots)

    @unittest.skipUnless(tls.sys.platform == 'win32', "Windows' own check")
    def test_windows_own_check_is_the_second_connection(self):
        self.assertEqual([name for name, _ in tls.layers()], ['bundled', 'windows'])

    def test_main_installs_the_handler_for_every_request(self):
        opener = urllib.request._opener
        try:
            with patch.object(helper, 'runtime_check', return_value={'ok': True}):
                helper.main(['--self-test'])
            self.assertTrue(any(isinstance(h, tls.HTTPSHandler) for h in urllib.request._opener.handlers))
        finally:
            urllib.request.install_opener(opener)


if __name__ == '__main__':
    unittest.main()
