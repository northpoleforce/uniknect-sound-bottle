import os
import ssl
import sys
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "micropython", "sound_bottle"))
import sb_comms


@pytest.mark.parametrize("tls", [True, False])
def test_device_refuses_cloud_before_network_or_factory(monkeypatch, tls):
    monkeypatch.setattr(sb_comms, "sys", SimpleNamespace(implementation=SimpleNamespace(name="micropython")))
    factory = Mock()
    dns = Mock()
    monkeypatch.setattr(sb_comms.socket, "getaddrinfo", dns)
    client = sb_comms.SoundHttpClient({"cloud_tls": tls}, socket_factory=factory)
    ok, error = client.fetch_nearby_capsules(0, 0)
    assert not ok
    assert "hostname verification unverified" in error
    dns.assert_not_called()
    factory.assert_not_called()


@pytest.mark.parametrize("host", ["example.com", "192.168.1.2", "localhost"])
def test_plaintext_non_loopback_host_is_rejected_before_dns(monkeypatch, host):
    dns = Mock()
    monkeypatch.setattr(sb_comms.socket, "getaddrinfo", dns)
    client = sb_comms.SoundHttpClient({"cloud_host": host, "cloud_tls": False})
    with pytest.raises(RuntimeError, match="restricted to local simulation"):
        client._open_conn()
    dns.assert_not_called()


def test_local_http_simulation_is_available():
    sock = object()
    factory = Mock(return_value=sock)
    client = sb_comms.SoundHttpClient({"cloud_host": "127.0.0.1", "cloud_tls": False}, factory)
    assert client._open_conn() == (sock, "127.0.0.1")
    factory.assert_called_once_with("127.0.0.1", 443, False, 15)


def test_tls_cannot_bypass_verification_with_socket_factory():
    factory = Mock()
    client = sb_comms.SoundHttpClient({"cloud_host": "example.com"}, factory)
    with pytest.raises(RuntimeError, match="custom socket factory"):
        client._open_conn()
    factory.assert_not_called()


def test_host_tls_uses_verified_context_and_closes_on_handshake_failure(monkeypatch):
    context = ssl.create_default_context()
    assert context.verify_mode == ssl.CERT_REQUIRED
    assert context.check_hostname
    sock = Mock()
    context_wrapper = Mock(verify_mode=context.verify_mode, check_hostname=context.check_hostname)
    context_wrapper.wrap_socket.side_effect = ssl.SSLCertVerificationError("hostname mismatch")
    monkeypatch.setattr(sb_comms.ssl, "create_default_context", lambda: context_wrapper)
    monkeypatch.setattr(sb_comms.socket, "getaddrinfo", lambda *args: [(None, None, None, None, ("127.0.0.1", 443))])
    monkeypatch.setattr(sb_comms.socket, "socket", lambda *args: sock)
    client = sb_comms.SoundHttpClient({"cloud_host": "example.com"})
    with pytest.raises(ssl.SSLCertVerificationError):
        client._open_conn()
    context_wrapper.wrap_socket.assert_called_once_with(sock, server_hostname="example.com")
    sock.close.assert_called_once()


@pytest.mark.parametrize("verify_mode,check_hostname", [(ssl.CERT_NONE, True), (ssl.CERT_REQUIRED, False)])
def test_host_rejects_unverified_context_before_network(monkeypatch, verify_mode, check_hostname):
    context = SimpleNamespace(verify_mode=verify_mode, check_hostname=check_hostname)
    monkeypatch.setattr(sb_comms.ssl, "create_default_context", lambda: context)
    dns = Mock()
    monkeypatch.setattr(sb_comms.socket, "getaddrinfo", dns)
    with pytest.raises(RuntimeError, match="verified TLS unavailable"):
        sb_comms.SoundHttpClient({})._open_conn()
    dns.assert_not_called()
