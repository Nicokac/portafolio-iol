"""Fixtures comunes a todos los tests."""
import pytest
import requests
from django.conf import settings
from django.core.cache import cache


@pytest.fixture(autouse=True)
def isolate_cache_and_network(monkeypatch):
    """Aisla los tests del `.env`, de la red y del cache: nunca usan la cuenta real de IOL."""

    def blocked_send(self, request, *args, **kwargs):
        raise requests.ConnectionError(f"HTTP real bloqueado en tests: {request.method} {request.url}")

    monkeypatch.setattr(requests.adapters.HTTPAdapter, "send", blocked_send)
    monkeypatch.setattr(settings, "IOL_USERNAME", "test-user")
    monkeypatch.setattr(settings, "IOL_PASSWORD", "test-password")
    monkeypatch.setattr(settings, "IOL_ACCESS_TOKEN", "")
    cache.clear()
    yield
    cache.clear()
