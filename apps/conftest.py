"""Fixtures comunes a todos los tests."""
import pytest
import requests
from django.core.cache import cache


@pytest.fixture(autouse=True)
def isolate_cache_and_network(monkeypatch):
    """Limpia el cache y bloquea HTTP real, para no usar la cuenta de IOL del `.env`."""

    def blocked_send(self, request, *args, **kwargs):
        raise requests.ConnectionError(f"HTTP real bloqueado en tests: {request.method} {request.url}")

    monkeypatch.setattr(requests.adapters.HTTPAdapter, "send", blocked_send)
    cache.clear()
    yield
    cache.clear()
