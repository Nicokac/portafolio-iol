from django.core.management.base import BaseCommand
from django.db.models import Max

from apps.core.services.ganancias_mensuales import get_precios_necesarios
from apps.core.services.iol_historical_price_service import IOLHistoricalPriceService
from apps.core.services.patrimonio_history import dia_local
from apps.portafolio_iol.models import ActivoPortafolioSnapshot


class Command(BaseCommand):
    help = "Sincroniza historicos IOL para simbolos actuales o un simbolo puntual"

    def add_arguments(self, parser):
        parser.add_argument("--simbolo", help="Simbolo puntual a sincronizar")
        parser.add_argument("--mercado", help="Mercado del simbolo puntual")
        parser.add_argument(
            "--statuses",
            nargs="+",
            help="Estados de cobertura a sincronizar dentro del portfolio actual (ej: missing partial unsupported)",
        )
        parser.add_argument(
            "--eligibility-reason-keys",
            nargs="+",
            dest="eligibility_reason_keys",
            help="Filtra exclusiones por reason_key al usar --statuses (ej: title_metadata_unresolved)",
        )

        parser.add_argument(
            "--desde-inicio",
            action="store_true",
            help="Completa los precios de todo lo que operaste, para la ganancia por mes de Evolucion",
        )

    def _sync_desde_inicio(self, service):
        ultima = ActivoPortafolioSnapshot.objects.aggregate(ultima=Max("fecha_extraccion"))["ultima"]
        pedidos = get_precios_necesarios(dia_local(ultima)) if ultima else []
        if not pedidos:
            raise SystemExit("Primero importa todos tus movimientos desde la pagina Importar movimientos.")
        textos = {"completo": "completo", "parcial": "parcial", "fallo": "sin precios", "sin_precios": "no cotiza"}
        for item in service.sync_precios_de_periodos(pedidos):
            linea = f"  {item['simbolo']}: {textos[item['estado']]}"
            linea += f" ({item['detalle']})" if item["detalle"] else ""
            estilo = self.style.WARNING if item["estado"] in {"fallo", "parcial"} else str
            self.stdout.write(estilo(linea))
        self.stdout.write(self.style.SUCCESS("Listo. Donde falten precios, Evolucion marca el mes como estimado."))

    def handle(self, *args, **options):
        service = IOLHistoricalPriceService()
        simbolo = options.get("simbolo")
        mercado = options.get("mercado")
        statuses = tuple(options.get("statuses") or ())
        eligibility_reason_keys = tuple(options.get("eligibility_reason_keys") or ())

        self.stdout.write("Sincronizando historicos IOL...")
        if options.get("desde_inicio"):
            if simbolo or mercado or statuses or eligibility_reason_keys:
                raise SystemExit("--desde-inicio no se combina con otras opciones")
            self._sync_desde_inicio(service)
            return

        if simbolo or mercado:
            if not simbolo or not mercado:
                raise SystemExit("Debe informar ambos parametros: --simbolo y --mercado")
            if statuses or eligibility_reason_keys:
                raise SystemExit("No se puede combinar --simbolo/--mercado con --statuses o --eligibility-reason-keys")
            result = service.sync_symbol_history(mercado=mercado, simbolo=simbolo)
            if result.get("success") and result.get("rows_received"):
                self.stdout.write(
                    self.style.SUCCESS(
                        f"  {mercado}:{simbolo}: created={result['created']} updated={result['updated']} rows={result['rows_received']}"
                    )
                )
                self.stdout.write(self.style.SUCCESS("Sincronizacion de historicos IOL completada"))
            else:
                self.stdout.write(
                    self.style.WARNING(
                        f"  {mercado}:{simbolo}: error={result.get('error') or 'sin precios'} rows={result.get('rows_received', 0)}"
                    )
                )
                self.stdout.write(self.style.WARNING("Sincronizacion de historicos IOL completada con fallos"))
            return

        if eligibility_reason_keys and not statuses:
            raise SystemExit("Debe informar --statuses cuando usa --eligibility-reason-keys")

        if statuses:
            result = service.sync_current_portfolio_symbols_by_status(
                statuses=statuses,
                eligibility_reason_keys=eligibility_reason_keys or None,
            )
            has_partial_failures = False
            for key, payload in result.get("results", {}).items():
                if payload.get("success"):
                    self.stdout.write(
                        f"  {key}: created={payload.get('created', 0)} updated={payload.get('updated', 0)} rows={payload['rows_received']}"
                    )
                else:
                    has_partial_failures = True
                    self.stdout.write(
                        self.style.WARNING(
                            f"  {key}: error={payload.get('error', 'unknown')} rows={payload.get('rows_received', 0)}"
                        )
                    )

            selected_count = int(result.get("selected_count") or 0)
            if selected_count == 0:
                self.stdout.write(
                    self.style.WARNING(
                        "Sincronizacion de historicos IOL sin simbolos seleccionados para los filtros indicados"
                    )
                )
                return

            if result.get("success", True) and not has_partial_failures:
                self.stdout.write(self.style.SUCCESS("Sincronizacion de historicos IOL completada"))
            else:
                self.stdout.write(self.style.WARNING("Sincronizacion de historicos IOL completada con fallos parciales"))
            return

        result = service.sync_current_portfolio_symbols()
        has_partial_failures = False
        for key, payload in result.get("results", {}).items():
            if payload.get("success"):
                self.stdout.write(
                    f"  {key}: created={payload['created']} updated={payload['updated']} rows={payload['rows_received']}"
                )
            else:
                has_partial_failures = True
                self.stdout.write(
                    self.style.WARNING(
                        f"  {key}: error={payload.get('error', 'unknown')} rows={payload.get('rows_received', 0)}"
                    )
                )

        if result.get("success", True) and not has_partial_failures:
            self.stdout.write(self.style.SUCCESS("Sincronizacion de historicos IOL completada"))
        else:
            self.stdout.write(self.style.WARNING("Sincronizacion de historicos IOL completada con fallos parciales"))
