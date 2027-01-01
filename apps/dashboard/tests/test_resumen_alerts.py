"""Alertas evaluadas en vivo y posiciones sin clasificar (D-013)."""
from decimal import Decimal

import pytest
from django.core.management import call_command
from django.urls import reverse
from django.utils import timezone

from apps.core.models import Alert
from apps.dashboard.selectors import get_active_alerts, get_unclassified_positions_summary
from apps.dashboard.tests.test_selectors import make_activo


@pytest.mark.django_db
def test_alerts_are_evaluated_without_celery_and_sorted_by_severity():
    make_activo(timezone.now(), "AAPL", Decimal("1000"), tipo="CEDEARS", ganancia_porcentaje=-30)

    alerts = get_active_alerts()

    assert [alert["tipo"] for alert in alerts][:2] == ["perdida_significativa", "concentracion_excesiva"]
    assert alerts[0]["tipo_label"] == "Pérdida Significativa"
    assert not Alert.objects.exists()


@pytest.mark.django_db
def test_unclassified_positions_disappear_after_loading_metadata():
    fecha = timezone.now()
    for simbolo in ("O", "PAMP", "TZXM7"):
        make_activo(fecha, simbolo, Decimal("100"))
    make_activo(fecha, "IOLDOLD", Decimal("100"), tipo="FondoComundeInversion")

    summary = get_unclassified_positions_summary()
    assert sorted(summary["symbols"]) == ["IOLDOLD", "O", "PAMP", "TZXM7"]
    assert summary["pct_invertido"] == 100.0

    call_command("cargar_metadata", verbosity=0)
    from django.core.cache import cache
    cache.clear()
    assert get_unclassified_positions_summary() == {"symbols": [], "pct_invertido": 0.0}


@pytest.mark.django_db
def test_resumen_shows_alerts_and_unclassified(client, django_user_model):
    client.force_login(django_user_model.objects.create_user("u", password="x"))
    make_activo(timezone.now(), "XYZ", Decimal("1000"), ganancia_porcentaje=-30)

    html = client.get(reverse("dashboard:dashboard")).content.decode()

    assert "Pérdida mayor a 20% en: XYZ (-30,0%)" in html
    assert "Sin clasificar: XYZ" in html
