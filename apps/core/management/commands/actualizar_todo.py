from django.core.management.base import BaseCommand, CommandError

from apps.core.services.actualizacion_service import actualizar_todo, registrar_actualizacion_automatica


class Command(BaseCommand):
    help = "Actualiza IOL, macro y precios del mercado. Pensado para una tarea diaria del sistema."

    def handle(self, *args, **options):
        resultados = actualizar_todo()
        registrar_actualizacion_automatica(resultados)
        for item in resultados:
            self.stdout.write(f"{item['fuente']}: {'OK' if item['ok'] else 'falló ' + ', '.join(item['fallas'])}")
        if not all(item["ok"] for item in resultados):
            raise CommandError("Algunos datos no se actualizaron.")
