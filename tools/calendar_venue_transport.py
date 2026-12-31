"""Bounded HTTPS recovery for DCE and GFEX, after source registration."""
import socket
import ssl
import subprocess
from urllib.error import HTTPError, URLError
from urllib.parse import urlparse

from calendar_automation import fetch_retry
from calendar_runtime import require


def eligible(url):
    parsed = urlparse(url)
    return parsed.scheme == 'https' and parsed.netloc in ('www.dce.com.cn', 'www.gfex.com.cn')


def failure(exc):
    """Public health data must never include raw exception strings or addresses."""
    if isinstance(exc, HTTPError):
        return {'stage': 'http', 'httpStatus': exc.code}
    err = exc.reason if isinstance(exc, URLError) else exc
    if isinstance(err, ssl.SSLCertVerificationError):
        return {'stage': 'certificate', 'verifyCode': getattr(err, 'verify_code', None)}
    if isinstance(err, ssl.SSLError):
        reason = getattr(err, 'reason', None)
        known = ('UNEXPECTED_EOF_WHILE_READING', 'SSLV3_ALERT_HANDSHAKE_FAILURE',
                 'TLSV1_ALERT_PROTOCOL_VERSION', 'WRONG_VERSION_NUMBER', 'CERTIFICATE_VERIFY_FAILED')
        return {'stage': 'tls', 'kind': reason if reason in known else 'ssl_error'}
    if isinstance(err, socket.gaierror):
        return {'stage': 'dns', 'errno': err.errno}
    if isinstance(err, TimeoutError):
        return {'stage': 'timeout'}
    if isinstance(err, OSError):
        return {'stage': 'connection', 'errno': err.errno}
    return {'stage': 'unknown'}


def transfer(fetch, url, info):
    # Use the existing retry budget, backoff and HTTP-denial rules. Never
    # switch clients after an HTTP response, certificate error or invalid body.
    attempts = info['transport'] = []

    def attempt(target):
        if len(attempts) == 2 and all(a['stage'] in ('connection', 'timeout') or
                                     a.get('kind') == 'UNEXPECTED_EOF_WHILE_READING'
                                     for a in attempts):
            record = {'client': 'curl'}
            attempts.append(record)
            return fetch(target, recovery=record)
        record = {'client': 'urllib', 'stage': 'request'}
        attempts.append(record)
        try:
            body = fetch(target)
        except (URLError, TimeoutError, ConnectionError) as exc:
            record.update(failure(exc))
            raise
        record['stage'] = 'received'
        return body

    return fetch_retry(attempt, url)


def recover(url, headers, record):
    """Last attempt only. Use system TLS verification and negotiated HTTP.
    No curl config, redirect following, URL expansion, cookies or internal retries.
    """
    require(eligible(url), 'calendar_venue_host_invalid')
    limit = 2_000_000
    cmd = ['curl', '--disable', '--silent', '--globoff', '--proto', '=https', '--tlsv1.2',
           '--max-time', '15', '--max-filesize', str(limit), '--max-redirs', '0',
           '--user-agent', headers['User-Agent'], '--header', 'Accept: '+headers['Accept'],
           '--write-out', r'\n%{response_code} %{time_connect} %{time_appconnect}', '--url', url]
    # Bound bytes even on older curl versions with chunked responses.
    record['stage'] = 'client'
    with subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL) as proc:
        data = proc.stdout.read(limit+129)
        if len(data) > limit+128:
            proc.kill()
            raise ValueError('calendar_source_size_invalid')
        code = proc.wait(timeout=16)
    body, sep, meta = data.rpartition(b'\n')
    record['exitCode'] = code
    if code:
        record['stage'] = {6:'dns', 7:'connection', 28:'timeout', 35:'tls',
                           60:'certificate', 63:'size'}.get(code, 'transport')
        if sep and len(meta.split()) == 3:
            _, tcp, tls = meta.split()
            record['tcpConnected'] = tcp != b'0.000000'
            record['tlsConnected'] = tls != b'0.000000'
        raise URLError('calendar_venue_transfer_failed')
    require(sep and len(meta.split()) == 3, 'calendar_venue_response_invalid')
    status = int(meta.split()[0])
    record.update(stage='http', httpStatus=status)
    if status != 200:
        raise HTTPError(url, status, 'calendar_venue_http_status', {}, None)
    require(0 < len(body) <= limit, 'calendar_source_size_invalid')
    record['stage'] = 'received'
    return body
