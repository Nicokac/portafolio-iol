import json
from decimal import Decimal
from django.contrib import messages
from django.contrib.auth.mixins import LoginRequiredMixin
from django.contrib.auth.mixins import UserPassesTestMixin
from django.core.exceptions import PermissionDenied
from django.http import HttpRequest, HttpResponse, QueryDict
from django.shortcuts import redirect
from django.urls import reverse
from django.contrib.auth.views import redirect_to_login
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.generic import TemplateView
from django.views import View
from apps.core.models import PortfolioParameters
from apps.core.services.actualizacion_service import ACCION, actualizar_todo, get_motivos
from apps.core.services.iol_historical_price_service import IOLHistoricalPriceService
from apps.core.services.iol_sync_service import IOLSyncService
from apps.core.services.local_macro_series_service import LocalMacroSeriesService
from apps.core.services.observability import record_state
from apps.core.services.portfolio_snapshot_service import PortfolioSnapshotService
from apps.core.services.benchmark_series_service import BenchmarkSeriesService
from apps.core.services.incremental_proposal_history_service import IncrementalProposalHistoryService
from apps.core.services.security_audit import record_sensitive_action
from apps.dashboard.historical_rebalance import build_huecos
from apps.dashboard.monthly_contribution import resolve_monthly_contribution
from apps.dashboard.objetivos_page import ObjetivosForm, SimulacionForm
from apps.dashboard.selector_cache import invalidate_selector_cache
from apps.dashboard.selectors import (
    get_analytics_v2_dashboard_summary,
    get_analytics_mensual,
    get_active_alerts,
    get_actividad_reciente,
    get_decision_engine_summary,
    get_planeacion_incremental_context,
    get_preferred_incremental_portfolio_proposal,
    get_dashboard_kpis,
    get_data_freshness,
    get_evolucion_historica,
    get_patrimonio_historico,
    get_evolucion_page,
    get_finviz_candidate_shortlist,
    get_finviz_opportunity_watchlist,
    get_finviz_portfolio_overlay,
    get_cartera_rows,
    get_estado_datos,
    get_estrategia_summary,
    get_exposicion_resto,
    get_incremental_proposal_history,
    get_macro_local_context,
    get_objetivos_tras_aporte,
    get_market_snapshot_feature_context,
    get_market_snapshot_history_feature_context,
    get_portfolio_parking_feature_context,
    get_posiciones_simulables,
    simular_operacion_actual,
    get_portafolio_enriquecido_actual,
    get_riesgo_page,
    get_riesgo_portafolio_detallado,
    get_unclassified_positions_summary,
    get_senales_rebalanceo,
)
from apps.dashboard.dashboard_incremental_actions import (
    handle_bulk_decide_incremental_proposal,
    handle_decide_incremental_proposal,
    handle_promote_incremental_backlog_front,
    handle_promote_incremental_baseline,
    handle_reactivate_deferred_incremental_proposal,
    handle_save_preferred_incremental_proposal,
)


ALLOWED_UI_MODES = {'compacto', 'denso'}
ALLOWED_RISK_PROFILES = {'conservador', 'moderado', 'agresivo'}


def _build_planeacion_history_redirect_url(post_data) -> str:
    redirect_url = reverse('dashboard:planeacion')
    query = QueryDict(mutable=True)

    decision_status_filter = str(post_data.get('decision_status_filter', '') or '').strip()
    history_priority_filter = str(post_data.get('history_priority_filter', '') or '').strip()
    history_deferred_fit_filter = str(post_data.get('history_deferred_fit_filter', '') or '').strip()
    history_future_purchase_source_filter = str(post_data.get('history_future_purchase_source_filter', '') or '').strip()
    history_sort = str(post_data.get('history_sort', '') or '').strip()

    if decision_status_filter:
        query['decision_status_filter'] = decision_status_filter
    if history_priority_filter:
        query['history_priority_filter'] = history_priority_filter
    if history_deferred_fit_filter:
        query['history_deferred_fit_filter'] = history_deferred_fit_filter
    if history_future_purchase_source_filter:
        query['history_future_purchase_source_filter'] = history_future_purchase_source_filter
    if history_sort:
        query['history_sort'] = history_sort

    encoded = query.urlencode()
    if encoded:
        return f"{redirect_url}?{encoded}#planeacion-aportes"
    return f"{redirect_url}#planeacion-aportes"


class DashboardBaseContextMixin:
    active_section = 'estrategia'

    @staticmethod
    def serialize_chart_data(data):
        return json.dumps(data, default=lambda o: float(o) if isinstance(o, Decimal) else str(o))

    @staticmethod
    def _ensure_context_value(context, key, factory):
        if key not in context:
            context[key] = factory()
        return context[key]

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)

        context['active_section'] = self.active_section
        context['ui_mode'] = self.request.session.get('ui_mode', 'compacto')
        context['risk_profile'] = self.request.session.get('risk_profile', 'moderado')
        context['current_path'] = self.request.get_full_path()
        return context


class DashboardKpiContextMixin(DashboardBaseContextMixin):
    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        self._ensure_context_value(context, 'kpis', get_dashboard_kpis)
        return context


class DashboardPortfolioContextMixin(DashboardKpiContextMixin):
    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        self._ensure_context_value(context, 'portafolio', get_portafolio_enriquecido_actual)
        return context


class DashboardMacroContextMixin(DashboardKpiContextMixin):
    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        total_iol = context['kpis'].get('total_iol')
        self._ensure_context_value(context, 'macro_local', lambda: get_macro_local_context(total_iol))
        return context


class DashboardMarketSupportContextMixin(DashboardBaseContextMixin):
    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context['market_snapshot_feature'] = get_market_snapshot_feature_context()
        context['market_snapshot_history_feature'] = get_market_snapshot_history_feature_context()
        context['parking_feature'] = get_portfolio_parking_feature_context()
        context['analytics_mensual'] = get_analytics_mensual()
        return context


class DashboardRiskSignalsContextMixin(DashboardBaseContextMixin):
    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context['senales_rebalanceo'] = get_senales_rebalanceo()
        context['riesgo_portafolio_detallado'] = get_riesgo_portafolio_detallado()
        return context


class DashboardFinvizContextMixin(DashboardBaseContextMixin):
    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context['finviz_candidate_shortlist'] = get_finviz_candidate_shortlist(limit=5)
        context['finviz_portfolio_overlay'] = get_finviz_portfolio_overlay()
        context['finviz_opportunity_watchlist'] = get_finviz_opportunity_watchlist()
        return context


class DashboardEvolutionContextMixin(DashboardBaseContextMixin):
    evolution_days = 30
    evolution_max_points = 14

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        to_json = self.serialize_chart_data
        evolucion_historica_obj = get_evolucion_historica(
            days=self.evolution_days, max_points=self.evolution_max_points
        )
        evolucion_historica_obj = {**evolucion_historica_obj, **build_huecos(evolucion_historica_obj['fechas'])}
        context['evolucion_historica_obj'] = evolucion_historica_obj
        context['evolucion_historica'] = to_json(evolucion_historica_obj)
        return context


class DashboardAlertsContextMixin(DashboardBaseContextMixin):
    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        alerts = get_active_alerts()
        context['alerts'] = alerts
        context['unclassified_positions'] = get_unclassified_positions_summary()
        context['alerts_critical_count'] = sum(1 for alert in alerts if alert.get('severidad') == 'critical')
        context['alerts_warning_count'] = sum(1 for alert in alerts if alert.get('severidad') == 'warning')
        return context


class DashboardView(
    LoginRequiredMixin,
    DashboardKpiContextMixin,
    DashboardRiskSignalsContextMixin,
    DashboardEvolutionContextMixin,
    TemplateView,
):
    template_name = 'dashboard/estrategia.html'
    active_section = 'estrategia'
    evolution_days = 365
    evolution_max_points = 120

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context['analytics_v2_summary'] = get_analytics_v2_dashboard_summary()
        context['estrategia'] = get_estrategia_summary()
        return context


class CarteraDetalleView(LoginRequiredMixin, DashboardPortfolioContextMixin, TemplateView):
    template_name = 'dashboard/cartera_detalle.html'
    active_section = 'estrategia'

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context['cartera'] = get_cartera_rows()
        context['market_snapshot_feature'] = get_market_snapshot_feature_context()
        return context


class RiesgoAvanzadoView(LoginRequiredMixin, DashboardBaseContextMixin, TemplateView):
    template_name = 'dashboard/riesgo_avanzado.html'
    active_section = 'estrategia'

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context['riesgo'] = get_riesgo_page()
        return context


class PlaneacionView(
    LoginRequiredMixin,
    DashboardPortfolioContextMixin,
    DashboardRiskSignalsContextMixin,
    DashboardFinvizContextMixin,
    DashboardMarketSupportContextMixin,
    TemplateView,
):
    template_name = 'dashboard/planeacion.html'
    active_section = 'planeacion'

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        monthly_contribution = resolve_monthly_contribution(self.request.GET)
        context['monthly_contribution'] = monthly_contribution
        context.update(
            get_planeacion_incremental_context(
                self.request.GET,
                user=self.request.user,
                capital_amount=monthly_contribution["amount"],
                history_limit=5,
            )
        )
        context['objetivos_tras_aporte'] = get_objetivos_tras_aporte(
            verdict=context.get('decision_engine_summary', {}).get('verdict') or {},
            aporte=monthly_contribution["amount"],
        )
        return context


class LaboratorioView(LoginRequiredMixin, DashboardBaseContextMixin, TemplateView):
    """Objetivos y simulador. El POST guarda los objetivos; la simulacion viaja por GET y no guarda nada."""

    template_name = 'dashboard/laboratorio.html'
    active_section = 'planeacion'

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        posiciones = get_posiciones_simulables()
        simulando = 'operacion' in self.request.GET
        simulacion_form = SimulacionForm(self.request.GET if simulando else None, posiciones=posiciones)
        if simulando and simulacion_form.is_valid():
            datos = simulacion_form.cleaned_data
            context['simulacion'] = simular_operacion_actual(**{**datos, 'importe': float(datos['importe'])})
        context.setdefault('objetivos_form', ObjetivosForm(initial=self._get_objetivos_actuales()))
        context['simulacion_form'] = simulacion_form
        context['hay_posiciones'] = bool(posiciones)
        return context

    def post(self, request, *args, **kwargs) -> HttpResponse:
        if not request.user.is_staff:
            record_sensitive_action(
                request, action='portfolio_parameters_update', status='denied', details={'reason': 'non_staff_user'}
            )
            raise PermissionDenied
        form = ObjetivosForm(request.POST)
        if not form.is_valid():
            return self.render_to_response(self.get_context_data(objetivos_form=form), status=400)
        params = PortfolioParameters.get_active_or_default()
        for campo, valor in form.cleaned_data.items():
            setattr(params, campo, valor)
        params.save()
        invalidate_selector_cache()
        record_sensitive_action(
            request,
            action='portfolio_parameters_update',
            status='success',
            details={
                campo: None if valor is None else float(valor) for campo, valor in form.cleaned_data.items()
            },
        )
        messages.success(request, 'Objetivos guardados. Estrategia y Planeación ya los usan.')
        return redirect('dashboard:laboratorio')

    @staticmethod
    def _get_objetivos_actuales() -> dict:
        params = PortfolioParameters.get_active_or_default()
        return {campo: getattr(params, campo) for campo in ObjetivosForm.base_fields}


class ResumenView(
    LoginRequiredMixin,
    DashboardMacroContextMixin,
    DashboardRiskSignalsContextMixin,
    DashboardMarketSupportContextMixin,
    DashboardEvolutionContextMixin,
    DashboardAlertsContextMixin,
    TemplateView,
):
    template_name = 'dashboard/resumen.html'
    active_section = 'resumen'
    evolution_days = 365
    evolution_max_points = 120

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context['freshness'] = get_data_freshness(context['macro_local'])
        context['exposicion_resto'] = get_exposicion_resto()
        context['patrimonio_historico'] = get_patrimonio_historico()
        context['actividad_reciente'] = get_actividad_reciente(days=30)
        return context


class AnalisisView(
    LoginRequiredMixin,
    DashboardFinvizContextMixin,
    TemplateView,
):
    template_name = 'dashboard/analisis.html'
    active_section = 'analisis'

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context['evolucion'] = get_evolucion_page()
        return context


class AnalysisSectionRedirectView(LoginRequiredMixin, View):
    target_route = 'dashboard:analisis'
    section_anchor = ''
    active_section = 'analisis'

    def get(self, request: HttpRequest, *args, **kwargs) -> HttpResponse:
        target = reverse(self.target_route)
        if self.section_anchor:
            target = f"{target}#{self.section_anchor}"
        return redirect(target)


class PerformanceView(AnalysisSectionRedirectView):
    section_anchor = 'evolucion-periodos'


class MetricasView(AnalysisSectionRedirectView):
    section_anchor = 'evolucion-metricas'


class RiesgoSectionRedirectView(AnalysisSectionRedirectView):
    """Rutas de las paginas de riesgo que ahora son secciones de Riesgo avanzado."""

    target_route = 'dashboard:riesgo_avanzado'
    active_section = 'estrategia'


class OpsView(LoginRequiredMixin, UserPassesTestMixin, DashboardBaseContextMixin, TemplateView):
    template_name = 'dashboard/ops.html'
    active_section = 'ops'

    def test_func(self):
        return bool(self.request.user and self.request.user.is_staff)

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context['estado'] = get_estado_datos()
        return context


class SetPreferencesView(LoginRequiredMixin, TemplateView):
    http_method_names = ['post']

    def post(self, request: HttpRequest, *args, **kwargs) -> HttpResponse:
        ui_mode = request.POST.get('ui_mode')
        risk_profile = request.POST.get('risk_profile')
        next_url = request.POST.get('next') or request.META.get('HTTP_REFERER') or '/'

        if ui_mode in ALLOWED_UI_MODES:
            request.session['ui_mode'] = ui_mode
        if risk_profile in ALLOWED_RISK_PROFILES:
            request.session['risk_profile'] = risk_profile

        if not url_has_allowed_host_and_scheme(
            url=next_url,
            allowed_hosts={request.get_host()},
            require_https=request.is_secure(),
        ):
            next_url = '/'

        return redirect(next_url)


class SavePreferredIncrementalProposalView(LoginRequiredMixin, View):
    http_method_names = ['post']

    def post(self, request: HttpRequest, *args, **kwargs) -> HttpResponse:
        return handle_save_preferred_incremental_proposal(
            request=request,
            get_preferred_incremental_portfolio_proposal=get_preferred_incremental_portfolio_proposal,
            get_decision_engine_summary=get_decision_engine_summary,
            history_service_factory=IncrementalProposalHistoryService,
            record_sensitive_action=record_sensitive_action,
        )


class PromoteIncrementalProposalBaselineView(LoginRequiredMixin, View):
    http_method_names = ['post']

    def post(self, request: HttpRequest, *args, **kwargs) -> HttpResponse:
        return handle_promote_incremental_baseline(
            request=request,
            history_service_factory=IncrementalProposalHistoryService,
            record_sensitive_action=record_sensitive_action,
            build_redirect_url=_build_planeacion_history_redirect_url,
        )


class PromoteIncrementalBacklogFrontView(LoginRequiredMixin, View):
    http_method_names = ['post']

    def post(self, request: HttpRequest, *args, **kwargs) -> HttpResponse:
        return handle_promote_incremental_backlog_front(
            request=request,
            history_service_factory=IncrementalProposalHistoryService,
            record_sensitive_action=record_sensitive_action,
            build_redirect_url=_build_planeacion_history_redirect_url,
        )


class ReactivateDeferredIncrementalProposalView(LoginRequiredMixin, View):
    http_method_names = ['post']

    def post(self, request: HttpRequest, *args, **kwargs) -> HttpResponse:
        return handle_reactivate_deferred_incremental_proposal(
            request=request,
            history_service_factory=IncrementalProposalHistoryService,
            record_sensitive_action=record_sensitive_action,
            build_redirect_url=_build_planeacion_history_redirect_url,
        )


class DecideIncrementalProposalView(LoginRequiredMixin, View):
    http_method_names = ['post']

    def post(self, request: HttpRequest, *args, **kwargs) -> HttpResponse:
        return handle_decide_incremental_proposal(
            request=request,
            history_service_factory=IncrementalProposalHistoryService,
            record_sensitive_action=record_sensitive_action,
            build_redirect_url=_build_planeacion_history_redirect_url,
        )


class BulkDecideIncrementalProposalView(LoginRequiredMixin, View):
    http_method_names = ['post']

    def post(self, request: HttpRequest, *args, **kwargs) -> HttpResponse:
        return handle_bulk_decide_incremental_proposal(
            request=request,
            history_service_factory=IncrementalProposalHistoryService,
            get_incremental_proposal_history=get_incremental_proposal_history,
            record_sensitive_action=record_sensitive_action,
            build_redirect_url=_build_planeacion_history_redirect_url,
        )


class StaffRequiredMixin(LoginRequiredMixin, UserPassesTestMixin):
    raise_exception = True

    def test_func(self):
        return bool(self.request.user and self.request.user.is_staff)

    def handle_no_permission(self):
        if not self.request.user.is_authenticated:
            return redirect_to_login(
                self.request.get_full_path(),
                self.get_login_url(),
                self.get_redirect_field_name(),
            )
        return UserPassesTestMixin.handle_no_permission(self)


class ActualizarTodoView(StaffRequiredMixin, View):
    http_method_names = ['post']

    def post(self, request: HttpRequest, *args, **kwargs) -> HttpResponse:
        resultados = actualizar_todo()
        invalidate_selector_cache()
        fallas = [item for item in resultados if not item['ok']]
        record_sensitive_action(
            request, action=ACCION, status='failed' if fallas else 'success', details={'resultados': resultados}
        )
        if fallas:
            detalle = '; '.join(f"{item['fuente']} ({', '.join(item['fallas'])})" for item in fallas)
            messages.warning(request, f'Actualizado, salvo: {detalle}.')
        else:
            messages.success(request, 'Todos los datos se actualizaron.')
        return redirect('dashboard:ops')


class RunSyncView(StaffRequiredMixin, View):
    http_method_names = ['post']

    def post(self, request: HttpRequest, *args, **kwargs) -> HttpResponse:
        results = IOLSyncService().sync_all()
        invalidate_selector_cache()
        success = bool(results.get('estado_cuenta') and results.get('portafolio_argentina'))
        record_sensitive_action(
            request,
            action='manual_sync',
            status='success' if success else 'failed',
            details={'results': results},
        )
        if success:
            snapshot_status = 'ok' if results.get('portfolio_snapshot') else 'sin snapshot'
            messages.success(
                request,
                f"Sincronizacion completada. Snapshot diario: {snapshot_status}."
            )
        else:
            failed = [key for key, value in results.items() if value is False]
            failed_text = ", ".join(failed) if failed else "sync"
            messages.error(request, f"Sincronizacion incompleta. Fallo en: {failed_text}.")
        return redirect('dashboard:ops' if request.POST.get('origen') == 'ops' else 'dashboard:dashboard')


class GenerateSnapshotView(StaffRequiredMixin, View):
    http_method_names = ['post']

    def post(self, request: HttpRequest, *args, **kwargs) -> HttpResponse:
        snapshot = PortfolioSnapshotService().generate_daily_snapshot()
        invalidate_selector_cache()
        record_sensitive_action(
            request,
            action='generate_snapshot',
            status='success' if snapshot is not None else 'failed',
            details={'snapshot_date': str(snapshot.fecha) if snapshot is not None else None},
        )
        if snapshot is not None:
            action = getattr(snapshot, "_refresh_action", "created")
            if action == "refreshed":
                messages.success(request, f"Snapshot actualizado para {snapshot.fecha}.")
            else:
                messages.success(request, f"Snapshot disponible para {snapshot.fecha}.")
        else:
            messages.error(request, "No fue posible generar el snapshot.")
        return redirect('dashboard:dashboard')


class SyncBenchmarksView(StaffRequiredMixin, View):
    http_method_names = ['post']

    def post(self, request: HttpRequest, *args, **kwargs) -> HttpResponse:
        try:
            result = BenchmarkSeriesService().sync_all(outputsize='compact')
            invalidate_selector_cache()
            has_failures = any(not payload.get('success', True) for payload in result.values())
            record_sensitive_action(
                request,
                action='sync_benchmarks',
                status='failed' if has_failures else 'success',
                details={'result': result},
            )
            failed = ', '.join(
                payload.get('symbol') or key for key, payload in result.items() if not payload.get('success', True)
            )
            if has_failures:
                messages.warning(request, f"Precios del mercado actualizados, salvo: {failed}.")
            else:
                messages.success(request, "Precios del mercado actualizados.")
        except Exception as exc:
            record_sensitive_action(
                request,
                action='sync_benchmarks',
                status='failed',
                details={'reason': 'exception', 'message': str(exc)},
            )
            messages.error(request, "No se pudieron actualizar los precios del mercado.")
        return redirect('dashboard:ops')


class SyncPreciosActivosView(StaffRequiredMixin, View):
    http_method_names = ['post']

    def post(self, request: HttpRequest, *args, **kwargs) -> HttpResponse:
        try:
            result = IOLHistoricalPriceService().sync_precios_activos()
            invalidate_selector_cache()
            failed = get_motivos(result)
            record_sensitive_action(
                request,
                action='sync_precios_activos',
                status='failed' if failed else 'success',
                details={'activos': len(result), 'fallas': failed},
            )
            if failed:
                messages.warning(request, f"Precios de tus activos actualizados, salvo: {', '.join(failed)}.")
            else:
                messages.success(request, "Precios de tus activos actualizados.")
        except Exception as exc:
            record_sensitive_action(
                request,
                action='sync_precios_activos',
                status='failed',
                details={'error_type': type(exc).__name__},
            )
            messages.error(request, "No se pudieron actualizar los precios de tus activos.")
        return redirect('dashboard:ops')


class SyncLocalMacroView(StaffRequiredMixin, View):
    http_method_names = ['post']

    def post(self, request: HttpRequest, *args, **kwargs) -> HttpResponse:
        try:
            result = LocalMacroSeriesService().sync_all()
            invalidate_selector_cache()
            summary = LocalMacroSeriesService.summarize_sync_result(result)
            record_state(summary['metric_name'], summary['state'], summary['extra'])
            has_failures = any(not payload.get('success', True) for payload in result.values())
            record_sensitive_action(
                request,
                action='sync_local_macro',
                status='failed' if has_failures else 'success',
                details={'result': result},
            )
            if has_failures:
                failed = ", ".join(
                    payload.get('title') or key for key, payload in result.items() if not payload.get('success', True)
                )
                messages.warning(request, f"Datos macro actualizados, salvo: {failed}.")
            else:
                messages.success(request, "Datos macro actualizados.")
        except Exception as exc:
            record_sensitive_action(
                request,
                action='sync_local_macro',
                status='failed',
                details={'reason': 'exception', 'message': str(exc)},
            )
            messages.error(request, "No fue posible sincronizar macro local.")
        return redirect('dashboard:dashboard' if request.POST.get('origen') == 'resumen' else 'dashboard:ops')


class RefreshIOLMarketSnapshotView(StaffRequiredMixin, View):
    http_method_names = ['post']

    def post(self, request: HttpRequest, *args, **kwargs) -> HttpResponse:
        service = IOLHistoricalPriceService()
        next_url = request.POST.get('next') or request.META.get('HTTP_REFERER') or reverse('dashboard:ops')
        if not url_has_allowed_host_and_scheme(
            next_url,
            allowed_hosts={request.get_host()},
            require_https=request.is_secure(),
        ):
            next_url = reverse('dashboard:ops')
        try:
            payload = service.refresh_and_persist_current_portfolio_market_snapshot(limit=25)
            rows = payload["rows"]
            summary = payload["summary"]
            persistence = payload.get("persistence") or {}
            has_available = int(summary.get('available_count') or 0) > 0
            record_sensitive_action(
                request,
                action='refresh_iol_market_snapshot',
                status='success',
                details={'summary': summary, 'rows': rows, 'persistence': persistence},
            )

            if int(summary.get('total_symbols') or 0) == 0:
                messages.info(request, "No hay simbolos del portfolio para validar market snapshot IOL.")
            elif has_available and int(summary.get('missing_count') or 0) == 0:
                messages.success(
                    request,
                    (
                        "Market snapshot IOL validado. "
                        f"{summary['available_count']} simbolo(s) disponibles, "
                        f"detalle {summary['detail_count']}, fallback {summary['fallback_count']}."
                    ),
                )
            else:
                messages.warning(
                    request,
                    (
                        "Market snapshot IOL refrescado con cobertura parcial. "
                        f"Disponibles {summary['available_count']}, "
                        f"missing {summary['missing_count']}, "
                        f"no elegibles {summary['unsupported_count']}. "
                        f"Persistidos {persistence.get('persisted_count', 0)}."
                    ),
                )
        except Exception as exc:
            record_sensitive_action(
                request,
                action='refresh_iol_market_snapshot',
                status='failed',
                details={'reason': 'exception', 'message': str(exc)},
            )
            messages.error(request, "No fue posible refrescar el market snapshot IOL.")
        return redirect(next_url)

