import pytest
from django.contrib.auth.models import User
from django.contrib.messages import get_messages
from django.urls import reverse
from django.utils import timezone

from apps.core.models import SensitiveActionAudit
from apps.operaciones_iol.models import OperacionIOL


@pytest.mark.django_db
def test_operaciones_list_view_redirects_anonymous(client):
    response = client.get(reverse("operaciones_iol:operaciones_list"))
    assert response.status_code == 302
    assert "/accounts/login/" in response["Location"]


def _crear(numero, simbolo="GGAL", **campos):
    valores = {
        "fecha_orden": timezone.now(), "tipo": "Compra", "estado": "terminada", "mercado": "BCBA",
        "modalidad": "precio_Mercado", **campos,
    }
    return OperacionIOL.objects.create(numero=numero, simbolo=simbolo, **valores)


@pytest.mark.django_db
def test_operaciones_list_shows_each_amount_in_its_currency(client):
    _crear("1", monto_operado=1000)
    _crear("2", "KO US$", tipo="Pago de Dividendos", monto_operado=5)
    _crear("3", "KO", tipo="Pago de Dividendos", aranceles_ars=3)
    client.force_login(User.objects.create_user(username="lista", password="testpass123"))

    response = client.get(reverse("operaciones_iol:operaciones_list"))

    body = response.content.decode()
    assert response.status_code == 200
    assert "<strong>$1.000,00</strong>" in body
    assert "<strong>US$5,00</strong>" in body
    assert "Solo gastos</span>" in body
    assert reverse("operaciones_iol:operacion_detail", args=["1"]) in body
    assert body.index('id="operaciones-tabla"') > body.index('id="operaciones-totales"')
    for solo_staff in ("Mantenimiento", "Actualizar desde IOL", "Importar movimientos"):
        assert solo_staff not in body


@pytest.mark.django_db
def test_operaciones_list_keeps_filters_when_changing_page(client):
    for numero in range(30):
        _crear(str(numero), "KO")
    _crear("99", "GGAL")
    client.force_login(User.objects.create_user(username="paginas", password="testpass123"))

    response = client.get(reverse("operaciones_iol:operaciones_list"), {"buscar": "KO", "tipo": "compras"})

    body = response.content.decode()
    assert response.context["totales"]["cantidad"] == 30
    assert 'href="?buscar=KO&amp;tipo=compras&amp;page=2"' in body
    segunda = client.get(reverse("operaciones_iol:operaciones_list"), {"buscar": "KO", "tipo": "compras", "page": 2})
    assert {fila["simbolo"] for fila in segunda.context["filas"]} == {"KO"}
    assert len(segunda.context["filas"]) == 5


@pytest.mark.django_db
def test_operaciones_list_shows_maintenance_to_staff(client):
    SensitiveActionAudit.objects.create(
        user=None,
        action="enrich_operaciones_filtered_details",
        status="failed",
        details={"filters": {"buscar": "KO", "tipo": "cobros"}, "selected_count": 2, "success_count": 1, "failed_numbers": ["7"]},
    )
    client.force_login(User.objects.create_user(username="staff-lista", password="testpass123", is_staff=True))

    body = client.get(reverse("operaciones_iol:operaciones_list")).content.decode()

    assert "No hay operaciones." in body
    assert "Búsqueda KO · Dividendos y rentas" in body
    assert "Falló. Completadas 1 de 2. Fallidas: 7" in body
    assert reverse("operaciones_iol:importar_movimientos") in body


@pytest.mark.django_db
def test_sync_operaciones_filtered_requires_staff(client):
    user = User.objects.create_user(username="operaciones-non-staff", password="testpass123")
    client.force_login(user)
    response = client.post(reverse("operaciones_iol:sync_operaciones_filtered"))
    assert response.status_code == 403


@pytest.mark.django_db
def test_sync_operaciones_filtered_calls_service_and_audits(client, monkeypatch):
    staff = User.objects.create_user(username="staff-operaciones", password="testpass123", is_staff=True)
    client.force_login(staff)

    captured = {}

    class DummyService:
        def sync_operaciones(self, params=None):
            captured["params"] = params
            return True

    monkeypatch.setattr("apps.operaciones_iol.views.IOLSyncService", lambda: DummyService())

    response = client.post(
        reverse("operaciones_iol:sync_operaciones_filtered"),
        {
            "buscar": "123456",
            "tipo": "compras",
            "fecha_desde": "2026-03-01",
            "fecha_hasta": "2026-03-21",
        },
        follow=True,
    )

    assert response.status_code == 200
    assert captured["params"] == {
        "numero": "123456",
        "fecha_desde": "2026-03-01",
        "fecha_hasta": "2026-03-21",
        "pais": "argentina",
    }
    messages = list(get_messages(response.wsgi_request))
    assert any("Operaciones actualizadas desde IOL" in str(message) for message in messages)
    audit = SensitiveActionAudit.objects.get(action="sync_operaciones_filtered")
    assert audit.status == "success"
    assert audit.user.username == "staff-operaciones"
    assert audit.details["filters"]["tipo"] == "compras"


@pytest.mark.django_db
def test_backfill_operaciones_filtered_country_requires_staff(client):
    user = User.objects.create_user(username="operaciones-non-staff-country", password="testpass123")
    client.force_login(user)
    response = client.post(reverse("operaciones_iol:backfill_operaciones_filtered_country"))
    assert response.status_code == 403


@pytest.mark.django_db
def test_backfill_operaciones_filtered_country_resolves_only_missing_rows_on_current_page(client, monkeypatch):
    staff = User.objects.create_user(username="staff-operaciones-country", password="testpass123", is_staff=True)
    client.force_login(staff)

    OperacionIOL.objects.create(
        numero="OP-COUNTRY-READY",
        pais_consulta="argentina",
        fecha_orden=timezone.now(),
        tipo="Compra",
        estado="Terminada",
        mercado="BCBA",
        simbolo="MELI",
        modalidad="precio_Mercado",
    )
    OperacionIOL.objects.create(
        numero="OP-COUNTRY-1",
        fecha_orden=timezone.now() - timezone.timedelta(minutes=1),
        tipo="Compra",
        estado="Terminada",
        mercado="BCBA",
        simbolo="GGAL",
        modalidad="precio_Mercado",
    )
    OperacionIOL.objects.create(
        numero="OP-COUNTRY-2",
        fecha_orden=timezone.now() - timezone.timedelta(minutes=2),
        tipo="Compra",
        estado="Terminada",
        mercado="BCBA",
        simbolo="YPFD",
        modalidad="precio_Mercado",
    )

    attempts = []

    class DummyService:
        def sync_operaciones(self, params=None):
            params = params or {}
            attempts.append((params.get("numero"), params.get("pais")))
            numero = str(params.get("numero"))
            pais = str(params.get("pais"))
            if numero == "OP-COUNTRY-1" and pais == "argentina":
                operacion = OperacionIOL.objects.get(numero=numero)
                operacion.pais_consulta = "argentina"
                operacion.save(update_fields=["pais_consulta"])
                return True
            if numero == "OP-COUNTRY-2" and pais == "estados_Unidos":
                operacion = OperacionIOL.objects.get(numero=numero)
                operacion.pais_consulta = "estados_Unidos"
                operacion.save(update_fields=["pais_consulta"])
                return True
            return False

    monkeypatch.setattr("apps.operaciones_iol.views.IOLSyncService", lambda: DummyService())

    response = client.post(
        reverse("operaciones_iol:backfill_operaciones_filtered_country"),
        {
            "tipo": "compras",
            "page": "1",
        },
        follow=True,
    )

    assert response.status_code == 200
    assert attempts == [
        ("OP-COUNTRY-1", "argentina"),
        ("OP-COUNTRY-2", "argentina"),
        ("OP-COUNTRY-2", "estados_Unidos"),
    ]
    assert OperacionIOL.objects.get(numero="OP-COUNTRY-1").pais_consulta == "argentina"
    assert OperacionIOL.objects.get(numero="OP-COUNTRY-2").pais_consulta == "estados_Unidos"
    messages = list(get_messages(response.wsgi_request))
    assert any("País completado en 2." in str(message) for message in messages)
    audit = SensitiveActionAudit.objects.get(action="backfill_operaciones_filtered_country")
    assert audit.status == "success"
    assert audit.details["selected_count"] == 2
    assert audit.details["resolved_count"] == 2


@pytest.mark.django_db
def test_enrich_operaciones_filtered_details_requires_staff(client):
    user = User.objects.create_user(username="operaciones-non-staff-batch", password="testpass123")
    client.force_login(user)
    response = client.post(reverse("operaciones_iol:enrich_operaciones_filtered_details"))
    assert response.status_code == 403


@pytest.mark.django_db
def test_enrich_operaciones_filtered_details_enriches_only_missing_rows_on_current_page(client, monkeypatch):
    staff = User.objects.create_user(username="staff-operaciones-batch", password="testpass123", is_staff=True)
    client.force_login(staff)

    OperacionIOL.objects.create(
        numero="OP-ENRICHED",
        fecha_orden=timezone.now(),
        tipo="Compra",
        estado="Terminada",
        estado_actual="terminada",
        mercado="BCBA",
        simbolo="MELI",
        modalidad="precio_Mercado",
        moneda="peso_Argentino",
    )
    OperacionIOL.objects.create(
        numero="OP-MISSING-1",
        fecha_orden=timezone.now() - timezone.timedelta(minutes=1),
        tipo="Compra",
        estado="Terminada",
        mercado="BCBA",
        simbolo="GGAL",
        modalidad="precio_Mercado",
    )
    OperacionIOL.objects.create(
        numero="OP-MISSING-2",
        fecha_orden=timezone.now() - timezone.timedelta(minutes=2),
        tipo="Compra",
        estado="Terminada",
        mercado="BCBA",
        simbolo="YPFD",
        modalidad="precio_Mercado",
    )

    enriched = []

    class DummyService:
        def sync_operacion_detalle(self, numero):
            enriched.append(str(numero))
            operacion = OperacionIOL.objects.get(numero=str(numero))
            operacion.moneda = "peso_Argentino"
            operacion.save()
            return True

    monkeypatch.setattr("apps.operaciones_iol.views.IOLSyncService", lambda: DummyService())

    response = client.post(
        reverse("operaciones_iol:enrich_operaciones_filtered_details"),
        {
            "tipo": "compras",
            "page": "1",
        },
        follow=True,
    )

    assert response.status_code == 200
    assert enriched == ["OP-MISSING-1", "OP-MISSING-2"]
    messages = list(get_messages(response.wsgi_request))
    assert any("Detalles completados: 2." in str(message) for message in messages)
    audit = SensitiveActionAudit.objects.get(action="enrich_operaciones_filtered_details")
    assert audit.status == "success"
    assert audit.details["selected_count"] == 2
    assert audit.details["success_count"] == 2


@pytest.mark.django_db
def test_operacion_detail_view_renders_existing_detail(client):
    operacion = OperacionIOL.objects.create(
        numero="167788363",
        fecha_orden=timezone.now(),
        fecha_alta=timezone.now(),
        fecha_operada=timezone.now(),
        validez=timezone.now(),
        tipo="Compra",
        estado="Terminada",
        estado_actual="terminada",
        mercado="BCBA",
        simbolo="MCD",
        moneda="peso_Argentino",
        cantidad=4,
        monto=98300,
        modalidad="precio_Mercado",
        precio=19950,
        monto_operacion=78720,
        aranceles_ars=523.89,
        plazo="a24horas",
        estados_detalle=[{"detalle": "Terminada", "fecha": "2026-03-18T14:05:58.507"}],
        aranceles_detalle=[{"tipo": "Comision", "neto": 393.6, "iva": 82.66, "moneda": "PESO_ARGENTINO"}],
        operaciones_detalle=[{"fecha": "2026-03-18T14:05:57", "cantidad": 4, "precio": 19680}],
    )
    user = User.objects.create_user(username="operacion-detail-user", password="testpass123")
    client.force_login(user)

    response = client.get(reverse("operaciones_iol:operacion_detail", args=[operacion.numero]))

    assert response.status_code == 200
    body = response.content.decode()
    assert "Compra de MCD" in body
    assert "Operación 167788363" in body
    assert "<strong>$78.720,00</strong>" in body
    assert "18/03/26 14:05" in body
    for titulo in ("Cómo se ejecutó", "Detalle de gastos", "Historial", "Actualizar desde IOL"):
        assert titulo in body


@pytest.mark.django_db
def test_operacion_detail_view_syncs_missing_detail_on_demand(client, monkeypatch):
    operacion = OperacionIOL.objects.create(
        numero="167788363",
        fecha_orden=timezone.now(),
        tipo="Compra",
        estado="Terminada",
        mercado="BCBA",
        simbolo="MCD",
        modalidad="precio_Mercado",
    )
    user = User.objects.create_user(username="operacion-sync-user", password="testpass123")
    client.force_login(user)

    class DummyService:
        def sync_operacion_detalle(self, numero):
            updated = OperacionIOL.objects.get(numero=str(numero))
            updated.moneda = "peso_Argentino"
            updated.estado_actual = "terminada"
            updated.estados_detalle = [{"detalle": "Terminada", "fecha": "2026-03-18T14:05:58.507"}]
            updated.operaciones_detalle = [{"fecha": "2026-03-18T14:05:57", "cantidad": 4, "precio": 19680}]
            updated.aranceles_detalle = [{"tipo": "Comision", "neto": 393.6, "iva": 82.66, "moneda": "PESO_ARGENTINO"}]
            updated.save()
            return True

    monkeypatch.setattr("apps.operaciones_iol.views.IOLSyncService", lambda: DummyService())

    response = client.get(reverse("operaciones_iol:operacion_detail", args=[operacion.numero]))

    assert response.status_code == 200
    operacion.refresh_from_db()
    assert operacion.moneda == "peso_Argentino"
    messages = list(get_messages(response.wsgi_request))
    assert any("Detalle actualizado desde IOL" in str(message) for message in messages)


@pytest.mark.django_db
def test_operacion_detail_view_post_resync_updates_detail_and_audits(client, monkeypatch):
    operacion = OperacionIOL.objects.create(
        numero="167788363",
        fecha_orden=timezone.now(),
        tipo="Compra",
        estado="Terminada",
        mercado="BCBA",
        simbolo="MCD",
        modalidad="precio_Mercado",
    )
    user = User.objects.create_user(username="operacion-post-sync-user", password="testpass123")
    client.force_login(user)

    class DummyService:
        def sync_operacion_detalle(self, numero):
            updated = OperacionIOL.objects.get(numero=str(numero))
            updated.moneda = "peso_Argentino"
            updated.estado_actual = "terminada"
            updated.estados_detalle = [{"detalle": "En Proceso", "fecha": "2026-03-18T14:05:58.4"}]
            updated.save()
            return True

    monkeypatch.setattr("apps.operaciones_iol.views.IOLSyncService", lambda: DummyService())

    response = client.post(reverse("operaciones_iol:operacion_detail", args=[operacion.numero]), follow=True)

    assert response.status_code == 200
    operacion.refresh_from_db()
    assert operacion.moneda == "peso_Argentino"
    messages = list(get_messages(response.wsgi_request))
    assert any("Detalle actualizado desde IOL" in str(message) for message in messages)

    audit = SensitiveActionAudit.objects.get(action="operacion_detail_resync")
    assert audit.status == "success"
    assert audit.details["numero"] == operacion.numero
