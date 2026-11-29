"""Offline tests for the SSRF-hardened pinned webhook delivered path.

Every other test mocks ``deliver_webhook`` wholesale, so the pinning adapter,
the redirect refusal, and the pinned-session lifecycle were previously never
exercised. All network access is mocked; no sockets are opened.
"""

import ssl
from unittest.mock import Mock, patch
from urllib.parse import urlsplit

import pytest
import requests
from requests.exceptions import SSLError

from src.notify import _PinnedHTTPSAdapter, deliver_webhook


def _request(url: str):
    request = Mock()
    request.url = url
    return request


def test_pinned_adapter_rejects_proxies():
    adapter = _PinnedHTTPSAdapter("93.184.216.34", "hooks.example")
    with pytest.raises(requests.RequestException, match="Proxies are not supported"):
        adapter.get_connection_with_tls_context(
            _request("https://hooks.example/hook"), verify=True, proxies={"https": "http://p:1"}
        )


def test_pinned_adapter_rejects_url_change_and_non_https():
    adapter = _PinnedHTTPSAdapter("93.184.216.34", "hooks.example")
    with pytest.raises(requests.RequestException, match="Pinned webhook URL changed"):
        adapter.get_connection_with_tls_context(
            _request("https://evil.example/hook"), verify=True
        )
    with pytest.raises(requests.RequestException, match="Pinned webhook URL changed"):
        adapter.get_connection_with_tls_context(
            _request("http://hooks.example/hook"), verify=True
        )


def test_pinned_adapter_requires_certificate_verification():
    adapter = _PinnedHTTPSAdapter("93.184.216.34", "hooks.example")
    with pytest.raises(SSLError, match="requires TLS certificate verification"):
        adapter.get_connection_with_tls_context(
            _request("https://hooks.example/hook"), verify=False
        )


def test_pinned_adapter_rejects_disabled_verify_mode_in_context():
    adapter = _PinnedHTTPSAdapter("93.184.216.34", "hooks.example")
    adapter.build_connection_pool_key_attributes = Mock(
        return_value=(None, {"ssl_context": Mock(verify_mode=ssl.CERT_NONE)})
    )
    with pytest.raises(SSLError, match="TLS verification is not configured"):
        adapter.get_connection_with_tls_context(
            _request("https://hooks.example/hook"), verify=True
        )


def test_pinned_adapter_rejects_missing_ca_verification():
    adapter = _PinnedHTTPSAdapter("93.184.216.34", "hooks.example")
    adapter.build_connection_pool_key_attributes = Mock(
        return_value=(None, {"cert_reqs": "CERT_NONE"})
    )
    with pytest.raises(SSLError, match="CA verification could not be established"):
        adapter.get_connection_with_tls_context(
            _request("https://hooks.example/hook"), verify=True
        )


def test_pinned_adapter_pins_ip_but_keeps_hostname_for_tls():
    adapter = _PinnedHTTPSAdapter("93.184.216.34", "hooks.example")
    adapter.build_connection_pool_key_attributes = Mock(
        return_value=(None, {"cert_reqs": ssl.CERT_REQUIRED, "ca_certs": "/etc/ca.pem"})
    )
    pool = adapter.get_connection_with_tls_context(
        _request("https://hooks.example/hook"), verify=True
    )
    assert pool.host == "93.184.216.34"
    assert pool.port == 443
    assert pool.assert_hostname == "hooks.example"
    # Reused across requests rather than rebuilt per call.
    assert adapter.get_connection_with_tls_context(
        _request("https://hooks.example/other"), verify=True
    ) is pool
    request = _request("https://hooks.example/hook")
    request.headers = {}
    adapter.add_headers(request)
    assert request.headers["Host"] == urlsplit("https://hooks.example/hook").netloc
    adapter.close()
    assert adapter._pool is None


def test_pinned_delivery_requires_hostname():
    result = deliver_webhook("https:///nohost", {"event": "x"}, pinned_ip="93.184.216.34")
    assert result.success is False
    assert result.attempts == 1
    assert "no hostname" in (result.last_error or "")


def test_pinned_delivery_uses_session_and_closes_it():
    session = Mock()
    session.post.return_value = Mock(status_code=200, raise_for_status=Mock(return_value=None))
    with patch("src.notify.requests.Session", return_value=session), \
            patch("src.notify._PinnedHTTPSAdapter") as adapter_cls, \
            patch("src.notify.requests.post") as plain_post:
        result = deliver_webhook(
            "https://hooks.example/hook", {"event": "x"}, pinned_ip="93.184.216.34"
        )
    assert result.success is True
    # The validated-IP session is used, never the ambient-env requests.post.
    session.mount.assert_called_once()
    adapter_cls.assert_called_once_with("93.184.216.34", "hooks.example")
    plain_post.assert_not_called()
    session.post.assert_called_once()
    assert session.post.call_args.kwargs["allow_redirects"] is True
    session.close.assert_called_once()
    assert session.trust_env is False


def test_pinned_adapter_ssl_guard_failures_surface_as_delivery_failures():
    """A rejected TLS setup must become a DeliveryResult, never an exception.

    Regression: the guards used to raise ``requests.SSLError``, which does not
    exist at the module top level, so the AttributeError escaped the
    RequestException handler and killed the caller.
    """
    session = Mock()
    session.post.side_effect = SSLError(
        "Pinned webhook delivery requires TLS certificate verification."
    )
    with patch("src.notify.requests.Session", return_value=session), \
            patch("src.notify._PinnedHTTPSAdapter"):
        result = deliver_webhook(
            "https://hooks.example/hook",
            {"event": "x"},
            pinned_ip="93.184.216.34",
            max_attempts=1,
            sleep=lambda _: None,
        )
    assert result.success is False
    assert result.attempts == 1
    assert "requires TLS certificate verification" in (result.last_error or "")


def test_pinned_delivery_closes_session_after_exhausting_retries():
    session = Mock()
    session.post.side_effect = requests.ConnectionError("refused")
    with patch("src.notify.requests.Session", return_value=session), \
            patch("src.notify._PinnedHTTPSAdapter"):
        result = deliver_webhook(
            "https://hooks.example/hook",
            {"event": "x"},
            pinned_ip="93.184.216.34",
            max_attempts=2,
            sleep=lambda _: None,
        )
    assert result.success is False
    assert result.attempts == 2
    assert "refused" in (result.last_error or "")
    session.close.assert_called_once()


def test_redirects_are_refused_when_disallowed():
    """A 3xx must fail delivery, not follow to an unvalidated destination."""
    response = Mock()
    response.status_code = 302
    response.raise_for_status.return_value = None
    with patch("src.notify.requests.post", return_value=response) as post:
        result = deliver_webhook(
            "https://hooks.example/hook",
            {"event": "x"},
            max_attempts=1,
            allow_redirects=False,
            sleep=lambda _: None,
        )
    assert result.success is False
    assert "redirects are not allowed" in (result.last_error or "")
    assert post.call_args.kwargs["allow_redirects"] is False


def test_redirects_are_followed_when_allowed():
    response = Mock()
    response.status_code = 302
    response.raise_for_status.return_value = None
    with patch("src.notify.requests.post", return_value=response):
        result = deliver_webhook("https://hooks.example/hook", {"event": "x"})
    assert result.success is True
