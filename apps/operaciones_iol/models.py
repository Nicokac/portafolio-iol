from django.db import models


class OperacionIOL(models.Model):
    numero = models.CharField(max_length=50, unique=True)
    pais_consulta = models.CharField(max_length=50, blank=True)
    fecha_orden = models.DateTimeField()
    fecha_alta = models.DateTimeField(null=True, blank=True)
    validez = models.DateTimeField(null=True, blank=True)
    fecha_operada = models.DateTimeField(null=True, blank=True)
    tipo = models.CharField(max_length=50)
    estado = models.CharField(max_length=50)
    estado_actual = models.CharField(max_length=50, blank=True)
    mercado = models.CharField(max_length=50)
    simbolo = models.CharField(max_length=20)
    moneda = models.CharField(max_length=50, blank=True)
    cantidad = models.DecimalField(max_digits=20, decimal_places=4, null=True, blank=True)
    monto = models.DecimalField(max_digits=20, decimal_places=6, null=True, blank=True)
    modalidad = models.CharField(max_length=50)
    precio = models.DecimalField(max_digits=20, decimal_places=6, null=True, blank=True)
    cantidad_operada = models.DecimalField(max_digits=20, decimal_places=4, null=True, blank=True)
    precio_operado = models.DecimalField(max_digits=20, decimal_places=6, null=True, blank=True)
    monto_operado = models.DecimalField(max_digits=20, decimal_places=6, null=True, blank=True)
    monto_operacion = models.DecimalField(max_digits=20, decimal_places=6, null=True, blank=True)
    aranceles_ars = models.DecimalField(max_digits=20, decimal_places=6, null=True, blank=True)
    aranceles_usd = models.DecimalField(max_digits=20, decimal_places=6, null=True, blank=True)
    plazo = models.CharField(max_length=50, null=True, blank=True)
    fondos_para_operacion = models.JSONField(null=True, blank=True)
    estados_detalle = models.JSONField(default=list, blank=True)
    aranceles_detalle = models.JSONField(default=list, blank=True)
    operaciones_detalle = models.JSONField(default=list, blank=True)

    class Meta:
        ordering = ['-fecha_orden']
        indexes = [
            models.Index(fields=['fecha_orden']),
            models.Index(fields=['simbolo']),
            models.Index(fields=['estado']),
            models.Index(fields=['pais_consulta']),
        ]
        constraints = [
            models.CheckConstraint(
                condition=(
                    (models.Q(cantidad__gte=0) | models.Q(cantidad__isnull=True))
                    & (models.Q(monto__gte=0) | models.Q(monto__isnull=True))
                    & (models.Q(precio__gte=0) | models.Q(precio__isnull=True))
                    & (models.Q(cantidad_operada__gte=0) | models.Q(cantidad_operada__isnull=True))
                    & (models.Q(precio_operado__gte=0) | models.Q(precio_operado__isnull=True))
                    & (models.Q(monto_operado__gte=0) | models.Q(monto_operado__isnull=True))
                    & (models.Q(monto_operacion__gte=0) | models.Q(monto_operacion__isnull=True))
                    & (models.Q(aranceles_ars__gte=0) | models.Q(aranceles_ars__isnull=True))
                    & (models.Q(aranceles_usd__gte=0) | models.Q(aranceles_usd__isnull=True))
                ),
                name="operacion_iol_non_negative_amounts",
            ),
        ]

    def __str__(self):
        return f"{self.numero} - {self.simbolo} - {self.fecha_orden}"


class FlujoExterno(models.Model):
    """Plata o titulos que entran o salen de la cuenta. No guarda el banco ni el numero de cuenta."""

    class Tipo(models.TextChoices):
        APORTE = 'aporte', 'Aporte'
        RETIRO = 'retiro', 'Retiro'
        TITULOS_RECIBIDOS = 'titulos_recibidos', 'Títulos recibidos'
        TITULOS_ENVIADOS = 'titulos_enviados', 'Títulos enviados'

    numero = models.CharField(max_length=50)
    tipo = models.CharField(max_length=20, choices=Tipo.choices)
    fecha = models.DateField()
    moneda = models.CharField(max_length=3)
    monto = models.DecimalField(max_digits=20, decimal_places=2, null=True, blank=True)
    simbolo = models.CharField(max_length=20, blank=True)
    cantidad = models.DecimalField(max_digits=20, decimal_places=4, null=True, blank=True)

    class Meta:
        ordering = ['-fecha']
        indexes = [models.Index(fields=['fecha'])]
        constraints = [
            models.UniqueConstraint(fields=['numero', 'tipo', 'moneda'], name='flujo_externo_unico'),
            models.CheckConstraint(
                condition=(
                    (models.Q(monto__gte=0) | models.Q(monto__isnull=True))
                    & (models.Q(cantidad__gte=0) | models.Q(cantidad__isnull=True))
                ),
                name='flujo_externo_non_negative_amounts',
            ),
        ]

    def __str__(self):
        return f"{self.get_tipo_display()} - {self.fecha}"


class MovimientoCaucion(models.Model):
    """Plata colocada en caucion y su devolucion con intereses. Las dos filas llevan el mismo numero."""

    class Tipo(models.TextChoices):
        COLOCACION = 'colocacion', 'Colocación'
        LIQUIDACION = 'liquidacion', 'Liquidación'

    numero = models.CharField(max_length=50)
    tipo = models.CharField(max_length=20, choices=Tipo.choices)
    fecha = models.DateField()
    moneda = models.CharField(max_length=3)
    monto = models.DecimalField(max_digits=20, decimal_places=2)

    class Meta:
        ordering = ['-fecha']
        indexes = [models.Index(fields=['fecha'])]
        constraints = [
            models.UniqueConstraint(fields=['numero', 'tipo'], name='movimiento_caucion_unico'),
            models.CheckConstraint(condition=models.Q(monto__gte=0), name='movimiento_caucion_non_negative_amount'),
        ]

    def __str__(self):
        return f"{self.get_tipo_display()} de caución - {self.fecha}"


class ImportacionMovimientos(models.Model):
    """Periodo cubierto por cada planilla importada: fuera de el no se sabe si hubo aportes o retiros."""

    desde = models.DateField()
    hasta = models.DateField()
    creada = models.DateTimeField(auto_now_add=True)
    operaciones_nuevas = models.PositiveIntegerField(default=0)
    flujos_nuevos = models.PositiveIntegerField(default=0)
    # Las primeras importaciones no guardaban las cauciones.
    con_cauciones = models.BooleanField(default=False)

    class Meta:
        ordering = ['desde']

    def __str__(self):
        return f"{self.desde} - {self.hasta}"
