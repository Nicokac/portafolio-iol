from datetime import timedelta
from decimal import Decimal

import pytest
from django.contrib.auth.models import User
from django.core.cache import cache
from django.test import Client
from django.urls import reverse
from django.utils import timezone

from apps.core.models import FinvizFundamentalsSnapshot
from apps.portafolio_iol.models import ActivoPortafolioSnapshot, PortfolioSnapshot


@pytest.mark.django_db
class TestDashboardFeatureFlows:
    @pytest.fixture
    def auth_client(self):
        user = User.objects.create_user(username="flow-user", password="testpass123")
        client = Client(raise_request_exception=False)
        client.force_login(user)
        return client

    @pytest.fixture
    def finviz_data(self):
        """Carga una tenencia (MSFT) y una idea externa (NVDA) con cobertura Finviz."""
        cache.clear()
        now = timezone.now()
        ActivoPortafolioSnapshot.objects.create(
            fecha_extraccion=now,
            pais_consulta="argentina",
            simbolo="MSFT",
            descripcion="Cedear Microsoft",
            cantidad=1,
            comprometido=0,
            disponible_inmediato=1,
            puntos_variacion=0,
            variacion_diaria=0,
            ultimo_precio=500,
            ppc=450,
            ganancia_porcentaje=0,
            ganancia_dinero=0,
            valorizado=500,
            pais_titulo="argentina",
            mercado="bcba",
            tipo="CEDEARS",
            plazo="t1",
            moneda="peso_Argentino",
        )
        for symbol in ("MSFT", "NVDA"):
            FinvizFundamentalsSnapshot.objects.create(
                internal_symbol=symbol,
                finviz_symbol=symbol,
                captured_at=now,
                captured_date=now.date(),
                source_status="ok",
                data_quality="full",
                fwd_pe=Decimal("18"),
                peg=Decimal("1.2"),
                eps_next_y=Decimal("12"),
                eps_next_5y=Decimal("11"),
                sales_past_5y=Decimal("10"),
                roic=Decimal("20"),
                oper_m=Decimal("25"),
                profit_m=Decimal("18"),
                debt_eq=Decimal("0.4"),
                quick_r=Decimal("1.4"),
                curr_r=Decimal("1.8"),
                beta=Decimal("1.1"),
                change_pct=Decimal("2"),
                volume=3000000,
            )
        yield
        cache.clear()

    @pytest.mark.parametrize(
        ("route_name", "expected_template", "required_context_keys"),
        [
            ("dashboard:dashboard", "dashboard/resumen.html", ["kpis", "alerts", "macro_local", "market_snapshot_feature", "parking_feature", "evolucion_historica"]),
            ("dashboard:analisis", "dashboard/analisis.html", ["evolucion", "finviz_portfolio_overlay", "finviz_opportunity_watchlist"]),
            ("dashboard:estrategia", "dashboard/estrategia.html", ["kpis", "senales_rebalanceo", "analytics_v2_summary", "evolucion_historica"]),
            ("dashboard:cartera_detalle", "dashboard/cartera_detalle.html", ["kpis", "cartera", "market_snapshot_feature"]),
            ("dashboard:riesgo_avanzado", "dashboard/riesgo_avanzado.html", ["riesgo"]),
            ("dashboard:planeacion", "dashboard/planeacion.html", ["kpis", "portafolio", "senales_rebalanceo", "portfolio_scope_summary", "monthly_allocation_plan", "candidate_asset_ranking", "incremental_portfolio_simulation", "preferred_incremental_portfolio_proposal", "decision_engine_summary", "incremental_proposal_history", "incremental_proposal_tracking_baseline", "incremental_manual_decision_summary", "incremental_decision_executive_summary", "incremental_portfolio_simulation_comparison", "candidate_incremental_portfolio_comparison", "candidate_split_incremental_portfolio_comparison", "manual_incremental_portfolio_simulation_comparison", "finviz_candidate_shortlist"]),
            ("dashboard:laboratorio", "dashboard/laboratorio.html", ["kpis", "portafolio", "senales_rebalanceo", "portfolio_scope_summary"]),
        ],
    )
    def test_dashboard_routes_have_template_and_context(
        self, auth_client, route_name, expected_template, required_context_keys
    ):
        response = auth_client.get(reverse(route_name))

        assert response.status_code == 200
        assert expected_template in [template.name for template in response.templates]
        for key in required_context_keys:
            assert key in response.context

    def test_analysis_center_keeps_context_focused(self, auth_client):
        response = auth_client.get(reverse("dashboard:analisis"))

        assert response.status_code == 200
        assert "evolucion" in response.context
        assert "analytics_v2_summary" not in response.context
        assert "portafolio" not in response.context
        assert "market_snapshot_feature" not in response.context
        assert "macro_local" not in response.context
        assert "alerts" not in response.context

    def test_resumen_and_estrategia_now_load_distinct_context_families(self, auth_client):
        resumen = auth_client.get(reverse("dashboard:dashboard"))
        estrategia = auth_client.get(reverse("dashboard:estrategia"))

        assert resumen.status_code == 200
        assert estrategia.status_code == 200

        assert "alerts" in resumen.context
        assert "macro_local" in resumen.context
        assert "analytics_v2_summary" not in resumen.context
        assert "portafolio" not in resumen.context

        assert "analytics_v2_summary" in estrategia.context
        assert "estrategia" in estrategia.context
        assert "alerts" not in estrategia.context
        assert "macro_local" not in estrategia.context

    def test_evolucion_shows_metrics_and_finviz_with_data(self, auth_client, finviz_data):
        response = auth_client.get(reverse("dashboard:analisis"))
        content = response.content.decode("utf-8")

        assert response.status_code == 200
        for section in ("evolucion-metricas", "evolucion-finviz-cartera", "evolucion-finviz-ideas"):
            assert f'id="{section}"' in content
        assert "No las tenés" in content
        assert "Ya las tenés" in content

    def test_evolucion_shows_periods_and_metrics_with_history(self, auth_client):
        cache.clear()
        for day in range(31):
            PortfolioSnapshot.objects.create(
                fecha=timezone.localdate() - timedelta(days=day),
                total_iol=1300 - day * 10 + day % 2,
                liquidez_operativa=0,
                cash_management=0,
                portafolio_invertido=0,
                rendimiento_total=0,
                exposicion_usa=0,
                exposicion_argentina=0,
            )
        content = auth_client.get(reverse("dashboard:analisis")).content.decode("utf-8")
        cache.clear()

        assert "<strong>30 días</strong>" in content
        assert "30,0%" in content
        assert "comparar 90, 180 y 365 días" in content
        # Con 30 variaciones hay volatilidad; sin precios de SPY no hay comparacion.
        assert "No hay precios del mercado cargados." in content
        assert "Se calculan con" not in content

    def test_evolucion_hides_finviz_without_data(self, auth_client):
        cache.clear()
        content = auth_client.get(reverse("dashboard:analisis")).content.decode("utf-8")

        assert "Finviz" not in content
        assert "Hacen falta al menos dos días con datos" in content

    @pytest.mark.parametrize(
        ("route_name", "anchor"),
        [
            ("dashboard:performance", "#evolucion-periodos"),
            ("dashboard:metricas", "#evolucion-metricas"),
        ],
    )
    def test_analysis_legacy_routes_redirect_to_center_sections(self, auth_client, route_name, anchor):
        response = auth_client.get(reverse(route_name))

        assert response.status_code == 302
        assert response["Location"].endswith(f"{reverse('dashboard:analisis')}{anchor}")

    def test_legacy_resumen_route_redirects_to_canonical_dashboard(self, auth_client):
        response = auth_client.get(reverse("dashboard:resumen"))

        assert response.status_code == 302
        assert response["Location"].endswith(reverse("dashboard:dashboard"))

    def test_strategy_page_keeps_executive_reading_and_moves_inventory_out(self, auth_client):
        response = auth_client.get(reverse("dashboard:estrategia"))
        content = response.content.decode("utf-8")

        assert response.status_code == 200
        for text in ("Peor escenario", "Fragilidad", "Concentración", "Qué ajustar", "Composición"):
            assert text in content
        assert "Más sobre el riesgo" in content
        assert "Contexto local" in content
        assert "Evolución por bloque" in content
        assert reverse("dashboard:cartera_detalle") in content
        for text in ("Como leer esta hoja", "Analytics v2", "Integracion MVP", "Loss"):
            assert text not in content
        assert "Posiciones completas" not in content
        assert "Portafolio Invertido Completo" not in content
        assert "FCI / Cash Management" not in content
        assert "Capa operativa puntual" not in content
        assert "Ver detalle" not in content

    def test_planeacion_page_contains_critical_modules(self, auth_client):
        response = auth_client.get(reverse("dashboard:planeacion"))
        content = response.content.decode("utf-8")

        assert response.status_code == 200
        assert "Qué hacer con tu aporte de este mes." in content
        assert "Más detalle" in content
        assert 'id="planeacion-aportes"' in content
        assert "Tu plata hoy" in content
        assert "Patrimonio total" in content
        assert "Cash disponible" in content
        assert "Caución colocada" in content
        assert "Capital invertido" in content
        assert "Alertas y recomendaciones de la cartera" in content
        assert 'id="planeacion-diagnostico"' in content
        assert "Dólar e inflación" in content
        assert "Primera acci\u00f3n sugerida:" in content
        assert "recommendations-container" in content
        assert "simulation-activo" not in content
        assert "monthly-plan-result" not in content
        assert "optimization-result" not in content
        assert "Activos candidatos" in content
        assert 'id="planeacion-veredicto"' in content
        assert "Mercado local:" in content
        assert "Tu cartera:" in content
        assert "Bloque a reforzar" in content
        assert "Activos mejor ubicados" in content
        assert 'id="planeacion-compra-evaluada"' in content
        assert "Aporte de este mes ($)" in content
        assert "No comprar este mes" in content
        assert 'id="planeacion-motivos"' in content
        assert "Ejecutar decisi\u00f3n" not in content
        assert "Comparar alternativas" in content
        assert "Antes y después de comprar" in content
        assert "Variantes de la propuesta" in content
        assert "Propuestas guardadas" in content
        assert "Checklist de adopci\u00f3n de propuesta incremental" not in content
        assert "Workflow de decisi\u00f3n manual" not in content
        assert "Resumen ejecutivo de seguimiento incremental" not in content
        assert "Baseline incremental de seguimiento" not in content
        assert "Semaforizaci\u00f3n operativa del backlog incremental" not in content
        assert "Resumen operativo del frente de backlog y baseline" not in content
        assert "Drift vs propuesta preferida actual" not in content
        assert "Backlog pendiente vs baseline activo" not in content
        assert "Priorizaci\u00f3n operativa" not in content
        assert "Alertas de drift" not in content
        assert "Snapshot guardado vs propuesta actual" not in content
        assert "Aceptar visibles" in content or "Todavía no guardaste propuestas." in content
        assert "Comparar activos de un bloque" in content
        assert "Concentrar o repartir un bloque" in content
        assert "Comparar tus propios planes" in content
        assert "Herramienta secundaria: plan mensual por perfil" not in content
        assert "Plan mensual por perfil" not in content
        assert "Simulaci\u00f3n t\u00e1ctica" not in content
        assert "Optimizaci\u00f3n te\u00f3rica" not in content
        assert "Configuraci\u00f3n base" not in content
        assert "Abrir Laboratorio" in content

    def test_laboratorio_page_contains_advanced_modules(self, auth_client):
        response = auth_client.get(reverse("dashboard:laboratorio"))
        content = response.content.decode("utf-8")

        assert response.status_code == 200
        assert "Laboratorio de Planeaci\u00f3n" in content
        assert "simulation-activo" in content
        assert "monthly-plan-result" in content
        assert "optimization-result" in content
        assert "Plan mensual por perfil" in content
        assert "Optimización teórica" in content
        assert "Configuración base" in content
        assert "Guardar parámetros" in content

    def test_cartera_detalle_page_contains_inventory_and_operational_modules(self, auth_client):
        response = auth_client.get(reverse("dashboard:cartera_detalle"))
        content = response.content.decode("utf-8")

        assert response.status_code == 200
        assert "Todo lo que tenés" in content
        assert 'id="cartera"' in content
        for text in ("Capa operativa", "Liquidez Operativa", "Top 5 Posiciones"):
            assert text not in content

    def test_riesgo_avanzado_page_groups_advanced_modules(self, auth_client):
        response = auth_client.get(reverse("dashboard:riesgo_avanzado"))
        content = response.content.decode("utf-8")

        assert response.status_code == 200
        assert "Riesgo avanzado" in content
        for text in ("Escenarios", "Fragilidad", "Riesgo por activo", "Estilos de inversión", "Retorno esperado"):
            assert text in content
        for text in ("Abrir modulo", "Stress", "Breakdown", "used_fallback", "insufficient_history"):
            assert text not in content

    def test_preferences_are_reflected_in_body_class(self, auth_client):
        auth_client.post(
            reverse("dashboard:set_preferences"),
            {"ui_mode": "denso", "risk_profile": "agresivo", "next": reverse("dashboard:estrategia")},
        )
        response = auth_client.get(reverse("dashboard:estrategia"))
        content = response.content.decode("utf-8")

        assert response.status_code == 200
        assert 'class="profile-agresivo"' in content


