from django.urls import path

from apps.operaciones_iol.views import (
    BackfillOperacionesFilteredCountryView,
    EnrichOperacionesFilteredDetailsView,
    ImportarMovimientosView,
    OperacionDetailView,
    OperacionesListView,
    SyncOperacionesFilteredView,
)

app_name = 'operaciones_iol'

urlpatterns = [
    path('', OperacionesListView.as_view(), name='operaciones_list'),
    path('sync/', SyncOperacionesFilteredView.as_view(), name='sync_operaciones_filtered'),
    path('backfill-country/', BackfillOperacionesFilteredCountryView.as_view(), name='backfill_operaciones_filtered_country'),
    path('enrich-details/', EnrichOperacionesFilteredDetailsView.as_view(), name='enrich_operaciones_filtered_details'),
    path('importar/', ImportarMovimientosView.as_view(), name='importar_movimientos'),
    path('<slug:numero>/', OperacionDetailView.as_view(), name='operacion_detail'),
]
