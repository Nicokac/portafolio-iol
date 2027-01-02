import logging
from decimal import Decimal

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models, transaction
from django.utils import timezone

from apps.core.utils.token_crypto import decrypt_token, encrypt_token, is_encrypted_token


logger = logging.getLogger(__name__)


class IOLToken(models.Model):
    """Modelo para almacenar tokens de acceso a la API de IOL."""

    access_token = models.TextField(help_text="JWT access token")
    refresh_token = models.TextField(blank=True, null=True, help_text="Refresh token")
    expires_at = models.DateTimeField(help_text="Fecha de expiración del access token")

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-created_at']

    def __str__(self):
        return f"IOL Token expires {self.expires_at}"

    @property
    def is_expired(self):
        """Verifica si el token ha expirado."""
        return timezone.now() >= self.expires_at

    @classmethod
    def get_latest_valid_token(cls):
        """Obtiene el token más reciente que no haya expirado."""
        return cls.objects.filter(expires_at__gt=timezone.now()).first()

    def get_access_token(self):
        return self._get_and_migrate_token_field("access_token")

    def get_refresh_token(self):
        return self._get_and_migrate_token_field("refresh_token")

    def _get_and_migrate_token_field(self, field_name: str):
        raw_value = getattr(self, field_name)
        if raw_value in (None, ""):
            return raw_value

        plaintext = decrypt_token(raw_value)
        if is_encrypted_token(raw_value):
            return plaintext

        encrypted_value = encrypt_token(plaintext)
        type(self).objects.filter(pk=self.pk).update(**{field_name: encrypted_value})
        setattr(self, field_name, encrypted_value)
        logger.info("Migrated legacy IOL token field to encrypted format", extra={"field_name": field_name})
        return plaintext

    @classmethod
    def save_token(cls, access_token: str, refresh_token: str = None, expires_in: int = 3600):
        """Guarda un nuevo token de forma atomica, preservando un unico registro vigente."""
        expires_at = timezone.now() + timezone.timedelta(seconds=expires_in)
        encrypted_access_token = encrypt_token(access_token)
        encrypted_refresh_token = encrypt_token(refresh_token)

        with transaction.atomic():
            latest_token = cls.objects.order_by('-created_at', '-id').first()
            if latest_token is None:
                return cls.objects.create(
                    access_token=encrypted_access_token,
                    refresh_token=encrypted_refresh_token,
                    expires_at=expires_at,
                )

            cls.objects.exclude(pk=latest_token.pk).delete()
            latest_token.access_token = encrypted_access_token
            latest_token.refresh_token = encrypted_refresh_token
            latest_token.expires_at = expires_at
            latest_token.save(update_fields=['access_token', 'refresh_token', 'expires_at', 'updated_at'])
            return latest_token


class PortfolioParameters(models.Model):
    """Modelo para almacenar parámetros de configuración del portafolio."""

    # Pesos objetivo por categoría
    liquidez_target = models.DecimalField(
        max_digits=5, decimal_places=2, default=20.00,
        help_text="Porcentaje objetivo para liquidez (%)"
    )
    usa_target = models.DecimalField(
        max_digits=5, decimal_places=2, default=40.00,
        help_text="Porcentaje objetivo para activos USA (%)"
    )
    argentina_target = models.DecimalField(
        max_digits=5, decimal_places=2, default=30.00,
        help_text="Porcentaje objetivo para activos Argentina (%)"
    )
    emerging_target = models.DecimalField(
        max_digits=5, decimal_places=2, default=10.00,
        help_text="Porcentaje objetivo para mercados emergentes (%)"
    )

    # Objetivos por sector, sobre lo invertido. Vacío: ese sector no tiene objetivo.
    tecnologia_target = models.DecimalField(
        max_digits=5, decimal_places=2, default=Decimal("17.50"), null=True, blank=True,
        help_text="Porcentaje objetivo para tecnología (%)"
    )
    indices_target = models.DecimalField(
        max_digits=5, decimal_places=2, default=Decimal("22.50"), null=True, blank=True,
        help_text="Porcentaje objetivo para fondos de índice (%)"
    )
    bonos_target = models.DecimalField(
        max_digits=5, decimal_places=2, default=Decimal("12.50"), null=True, blank=True,
        help_text="Porcentaje objetivo para bonos (%)"
    )
    defensivos_target = models.DecimalField(
        max_digits=5, decimal_places=2, default=Decimal("12.50"), null=True, blank=True,
        help_text="Porcentaje objetivo para sectores defensivos (%)"
    )

    # Parámetros de riesgo
    max_single_position = models.DecimalField(
        max_digits=5, decimal_places=2, default=15.00,
        help_text="Máximo porcentaje por posición individual (%)"
    )
    risk_free_rate = models.DecimalField(
        max_digits=4, decimal_places=2, default=3.50,
        help_text="Tasa libre de riesgo (%)"
    )

    # Parámetros de rebalanceo
    rebalance_threshold = models.DecimalField(
        max_digits=4, decimal_places=2, default=5.00,
        help_text="Umbral para trigger de rebalanceo (%)"
    )

    # Configuración adicional
    is_active = models.BooleanField(default=True, help_text="Si estos parámetros están activos")
    name = models.CharField(max_length=100, default="Parámetros Principales",
                           help_text="Nombre descriptivo de la configuración")

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-created_at']
        verbose_name = "Parámetro de Portafolio"
        verbose_name_plural = "Parámetros de Portafolio"

        constraints = [
            models.CheckConstraint(
                condition=models.Q(
                    liquidez_target__gte=0,
                    liquidez_target__lte=100,
                    usa_target__gte=0,
                    usa_target__lte=100,
                    argentina_target__gte=0,
                    argentina_target__lte=100,
                    emerging_target__gte=0,
                    emerging_target__lte=100,
                ),
                name="portfolio_params_target_range_valid",
            ),
            models.CheckConstraint(
                condition=models.Q(
                    max_single_position__gte=0,
                    max_single_position__lte=100,
                    risk_free_rate__gte=-100,
                    risk_free_rate__lte=100,
                    rebalance_threshold__gte=0,
                    rebalance_threshold__lte=100,
                ),
                name="portfolio_params_risk_range_valid",
            ),
            models.CheckConstraint(
                condition=models.Q(
                    tecnologia_target__gte=0,
                    tecnologia_target__lte=100,
                    indices_target__gte=0,
                    indices_target__lte=100,
                    bonos_target__gte=0,
                    bonos_target__lte=100,
                    defensivos_target__gte=0,
                    defensivos_target__lte=100,
                ),
                name="portfolio_params_sector_range_valid",
            ),
            models.CheckConstraint(
                condition=models.expressions.RawSQL(
                    "(liquidez_target + usa_target + argentina_target + emerging_target) = 100",
                    params=[],
                    output_field=models.BooleanField(),
                ),
                name="portfolio_params_target_allocation_100",
            ),
        ]

    def __str__(self):
        return f"{self.name} ({'Activo' if self.is_active else 'Inactivo'})"

    def clean(self):
        errors = {}

        percentage_fields = (
            "liquidez_target",
            "usa_target",
            "argentina_target",
            "emerging_target",
            "tecnologia_target",
            "indices_target",
            "bonos_target",
            "defensivos_target",
            "max_single_position",
            "rebalance_threshold",
        )
        for field_name in percentage_fields:
            value = getattr(self, field_name)
            if value is None:
                continue
            if value < 0 or value > 100:
                errors[field_name] = "Debe estar entre 0 y 100."

        if self.risk_free_rate is not None and (
            self.risk_free_rate < Decimal("-100") or self.risk_free_rate > Decimal("100")
        ):
            errors["risk_free_rate"] = "Debe estar entre -100 y 100."

        if self.total_target_allocation != Decimal("100"):
            errors["__all__"] = "La asignación objetivo debe sumar 100%."
        elif sum(self.get_sector_targets_dict().values()) > 100:
            errors["__all__"] = "Los objetivos por sector no pueden sumar más de 100%."

        if errors:
            raise ValidationError(errors)

    @property
    def total_target_allocation(self):
        """Calcula el total de la asignación objetivo."""
        return (self.liquidez_target + self.usa_target +
                self.argentina_target + self.emerging_target)

    def is_valid_allocation(self):
        """Verifica si la asignación suma 100%."""
        return abs(self.total_target_allocation - 100) < 0.01

    @classmethod
    def get_active_parameters(cls):
        """Obtiene los parámetros activos."""
        return cls.objects.filter(is_active=True).first()

    @classmethod
    def get_active_or_default(cls):
        """Parámetros activos o, si no hay ninguno guardado, los valores por defecto sin guardar."""
        return cls.get_active_parameters() or cls()

    def get_target_weights_dict(self):
        """Retorna los pesos objetivo como diccionario."""
        return {
            'liquidez': float(self.liquidez_target),
            'usa': float(self.usa_target),
            'argentina': float(self.argentina_target),
            'emerging': float(self.emerging_target)
        }

    def get_sector_targets_dict(self):
        """Objetivos por categoría de sector, sin los que están vacíos."""
        targets = {
            'Tecnologia': self.tecnologia_target,
            'ETF core': self.indices_target,
            'Bonos': self.bonos_target,
            'Defensivos': self.defensivos_target,
        }
        return {sector: float(valor) for sector, valor in targets.items() if valor is not None}


class Alert(models.Model):
    """Modelo para almacenar alertas del portafolio."""

    SEVERITY_CHOICES = [
        ('info', 'Info'),
        ('warning', 'Warning'),
        ('critical', 'Critical'),
    ]

    ALERT_TYPES = [
        ('concentracion_excesiva', 'Concentración Excesiva'),
        ('liquidez_excesiva', 'Liquidez Excesiva'),
        ('exposicion_pais', 'Exposición País'),
        ('exposicion_sector', 'Exposición Sector'),
        ('perdida_significativa', 'Pérdida Significativa'),
    ]

    tipo = models.CharField(max_length=50, choices=ALERT_TYPES, help_text="Tipo de alerta")
    mensaje = models.TextField(help_text="Mensaje descriptivo de la alerta")
    severidad = models.CharField(max_length=10, choices=SEVERITY_CHOICES, help_text="Severidad de la alerta")
    valor = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True,
                               help_text="Valor numérico relacionado con la alerta")

    # Campos opcionales para contexto adicional
    simbolo = models.CharField(max_length=20, null=True, blank=True, help_text="Símbolo del activo relacionado")
    sector = models.CharField(max_length=100, null=True, blank=True, help_text="Sector relacionado")
    pais = models.CharField(max_length=100, null=True, blank=True, help_text="País relacionado")

    # Estado de la alerta
    is_active = models.BooleanField(default=True, help_text="Si la alerta está activa")
    is_acknowledged = models.BooleanField(default=False, help_text="Si la alerta ha sido reconocida")

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    acknowledged_at = models.DateTimeField(null=True, blank=True, help_text="Fecha de reconocimiento")

    class Meta:
        ordering = ['-created_at']
        indexes = [
            models.Index(fields=["is_active", "severidad", "created_at"], name="alert_active_sev_created_idx"),
        ]
        verbose_name = "Alerta"
        verbose_name_plural = "Alertas"

    def __str__(self):
        return f"[{self.severidad.upper()}] {self.tipo}: {self.mensaje[:50]}..."

    def acknowledge(self):
        """Marca la alerta como reconocida."""
        self.is_acknowledged = True
        self.acknowledged_at = timezone.now()
        self.save()

    @classmethod
    def get_active_alerts(cls):
        """Obtiene todas las alertas activas."""
        return cls.objects.filter(is_active=True)

    @classmethod
    def get_alerts_by_severity(cls, severity):
        """Obtiene alertas filtradas por severidad."""
        return cls.objects.filter(severidad=severity, is_active=True)


class SensitiveActionAudit(models.Model):
    """Auditoria persistente de acciones sensibles ejecutadas desde la app."""

    STATUS_CHOICES = [
        ("success", "Success"),
        ("failed", "Failed"),
        ("denied", "Denied"),
    ]

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="sensitive_action_audits",
    )
    action = models.CharField(max_length=64)
    status = models.CharField(max_length=16, choices=STATUS_CHOICES)
    ip_address = models.GenericIPAddressField(null=True, blank=True)
    details = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at", "-id"]
        verbose_name = "Sensitive action audit"
        verbose_name_plural = "Sensitive action audits"

    def __str__(self):
        username = self.user.username if self.user else "anonymous"
        return f"{self.action} [{self.status}] by {username}"


class IncrementalProposalSnapshot(models.Model):
    """Snapshot persistente de una propuesta incremental elegida desde Planeacion."""

    DECISION_STATUS_CHOICES = [
        ("pending", "Pending"),
        ("accepted", "Accepted"),
        ("deferred", "Deferred"),
        ("rejected", "Rejected"),
    ]

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="incremental_proposal_snapshots",
    )
    source_key = models.CharField(max_length=64)
    source_label = models.CharField(max_length=120)
    proposal_key = models.CharField(max_length=64)
    proposal_label = models.CharField(max_length=160)
    selected_context = models.CharField(max_length=160, blank=True, default="")
    capital_amount = models.DecimalField(max_digits=18, decimal_places=2)
    comparison_score = models.DecimalField(max_digits=10, decimal_places=4, null=True, blank=True)
    purchase_plan = models.JSONField(default=list, blank=True)
    simulation_delta = models.JSONField(default=dict, blank=True)
    simulation_interpretation = models.TextField(blank=True, default="")
    explanation = models.TextField(blank=True, default="")
    decision_score = models.PositiveSmallIntegerField(null=True, blank=True)
    decision_confidence = models.CharField(max_length=16, null=True, blank=True)
    decision_explanation = models.JSONField(null=True, blank=True)
    macro_state = models.CharField(max_length=24, null=True, blank=True)
    portfolio_state = models.CharField(max_length=24, null=True, blank=True)
    is_tracking_baseline = models.BooleanField(default=False)
    is_backlog_front = models.BooleanField(default=False)
    manual_decision_status = models.CharField(max_length=16, choices=DECISION_STATUS_CHOICES, default="pending")
    manual_decision_note = models.CharField(max_length=240, blank=True, default="")
    manual_decided_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["user", "created_at"]),
            models.Index(fields=["source_key", "created_at"]),
            models.Index(fields=["user", "manual_decision_status", "created_at"], name="inc_user_status_created_idx"),
            models.Index(fields=["user", "is_backlog_front", "manual_decision_status", "created_at"], name="inc_user_front_status_created"),
            models.Index(fields=["user", "is_tracking_baseline", "created_at"], name="inc_user_base_created_idx"),
        ]
        verbose_name = "Incremental proposal snapshot"
        verbose_name_plural = "Incremental proposal snapshots"

    def __str__(self):
        return f"{self.user_id}:{self.proposal_label} ({self.source_key})"


class BenchmarkSnapshot(models.Model):
    """Serie historica de benchmarks externos persistida localmente."""

    INTERVAL_CHOICES = [
        ("daily", "Daily"),
        ("weekly_adjusted", "Weekly Adjusted"),
    ]

    benchmark_key = models.CharField(max_length=50)
    symbol = models.CharField(max_length=20)
    source = models.CharField(max_length=32, default="alpha_vantage")
    interval = models.CharField(max_length=24, choices=INTERVAL_CHOICES, default="daily")
    fecha = models.DateField()
    close = models.DecimalField(max_digits=18, decimal_places=6)
    adjusted_close = models.DecimalField(max_digits=18, decimal_places=6, null=True, blank=True)
    volume = models.BigIntegerField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-fecha", "benchmark_key"]
        indexes = [
            models.Index(fields=["benchmark_key", "interval", "fecha"]),
            models.Index(fields=["symbol", "interval", "fecha"]),
        ]
        constraints = [
            models.UniqueConstraint(
                fields=["benchmark_key", "source", "interval", "fecha"],
                name="unique_benchmark_snapshot_per_interval",
            )
        ]

    def __str__(self):
        return f"{self.benchmark_key} {self.interval} {self.fecha} ({self.source})"


class IOLHistoricalPriceSnapshot(models.Model):
    """Serie historica diaria de precios por simbolo obtenida desde IOL."""

    simbolo = models.CharField(max_length=20)
    mercado = models.CharField(max_length=20)
    source = models.CharField(max_length=32, default="iol")
    fecha = models.DateField()
    open = models.DecimalField(max_digits=18, decimal_places=6, null=True, blank=True)
    high = models.DecimalField(max_digits=18, decimal_places=6, null=True, blank=True)
    low = models.DecimalField(max_digits=18, decimal_places=6, null=True, blank=True)
    close = models.DecimalField(max_digits=18, decimal_places=6)
    volume = models.BigIntegerField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-fecha", "simbolo"]
        indexes = [
            models.Index(fields=["simbolo", "mercado", "fecha"]),
            models.Index(fields=["mercado", "fecha"]),
        ]
        constraints = [
            models.UniqueConstraint(
                fields=["simbolo", "mercado", "source", "fecha"],
                name="unique_iol_historical_price_per_day",
            )
        ]

    def __str__(self):
        return f"{self.simbolo} {self.mercado} {self.fecha} ({self.source})"


class IOLMarketSnapshotObservation(models.Model):
    """Observacion puntual persistida de Cotizacion/CotizacionDetalle para lectura tactica reciente."""

    simbolo = models.CharField(max_length=20)
    mercado = models.CharField(max_length=20)
    source_key = models.CharField(max_length=32, default="cotizacion_detalle")
    snapshot_status = models.CharField(max_length=16, default="available")
    captured_at = models.DateTimeField()
    captured_date = models.DateField()
    descripcion = models.CharField(max_length=200, blank=True, default="")
    tipo = models.CharField(max_length=50, blank=True, default="")
    plazo = models.CharField(max_length=16, blank=True, default="")
    ultimo_precio = models.DecimalField(max_digits=18, decimal_places=6, null=True, blank=True)
    variacion = models.DecimalField(max_digits=12, decimal_places=6, null=True, blank=True)
    cantidad_operaciones = models.IntegerField(default=0)
    puntas_count = models.PositiveIntegerField(default=0)
    spread_abs = models.DecimalField(max_digits=18, decimal_places=6, null=True, blank=True)
    spread_pct = models.DecimalField(max_digits=12, decimal_places=6, null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-captured_at", "simbolo"]
        indexes = [
            models.Index(fields=["simbolo", "mercado", "captured_at"]),
            models.Index(fields=["captured_date", "mercado"]),
            models.Index(fields=["captured_date", "mercado", "plazo"]),
        ]
        constraints = [
            models.UniqueConstraint(
                fields=["simbolo", "mercado", "captured_at", "plazo"],
                name="unique_iol_market_snapshot_observation_by_plazo",
            )
        ]

    def __str__(self):
        return f"{self.simbolo} {self.mercado} {self.captured_at} ({self.source_key})"


class MacroSeriesSnapshot(models.Model):
    """Serie macro local persistida para contexto analitico del portafolio."""

    series_key = models.CharField(max_length=50)
    source = models.CharField(max_length=32)
    external_id = models.CharField(max_length=64)
    frequency = models.CharField(max_length=16)
    fecha = models.DateField()
    value = models.DecimalField(max_digits=18, decimal_places=6)
    metadata = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-fecha", "series_key"]
        indexes = [
            models.Index(fields=["series_key", "fecha"]),
            models.Index(fields=["source", "external_id", "fecha"]),
        ]
        constraints = [
            models.UniqueConstraint(
                fields=["series_key", "source", "fecha"],
                name="unique_macro_series_snapshot_per_day",
            )
        ]

    def __str__(self):
        return f"{self.series_key} {self.fecha} ({self.source})"


class IOLFCICatalogSnapshot(models.Model):
    """Catalogo diario persistido de Fondos Comunes de Inversion expuesto por IOL."""

    simbolo = models.CharField(max_length=24)
    descripcion = models.CharField(max_length=200, blank=True, default="")
    source = models.CharField(max_length=32, default="iol")
    captured_at = models.DateTimeField()
    captured_date = models.DateField()

    administradora = models.CharField(max_length=64, blank=True, default="")
    administradora_key = models.CharField(max_length=64, blank=True, default="")
    tipo_fondo = models.CharField(max_length=64, blank=True, default="")
    horizonte_inversion = models.CharField(max_length=64, blank=True, default="")
    rescate = models.CharField(max_length=16, blank=True, default="")
    perfil_inversor = models.CharField(max_length=64, blank=True, default="")
    perfil_inversor_key = models.CharField(max_length=64, blank=True, default="")
    moneda = models.CharField(max_length=64, blank=True, default="")
    pais = models.CharField(max_length=64, blank=True, default="")
    mercado = models.CharField(max_length=32, blank=True, default="")

    ultimo_operado = models.DecimalField(max_digits=18, decimal_places=6, null=True, blank=True)
    variacion = models.DecimalField(max_digits=12, decimal_places=6, null=True, blank=True)
    variacion_mensual = models.DecimalField(max_digits=12, decimal_places=6, null=True, blank=True)
    variacion_anual = models.DecimalField(max_digits=12, decimal_places=6, null=True, blank=True)
    monto_minimo = models.DecimalField(max_digits=18, decimal_places=6, null=True, blank=True)
    fecha_corte = models.DateTimeField(null=True, blank=True)

    metadata = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-captured_date", "simbolo"]
        indexes = [
            models.Index(fields=["captured_date", "tipo_fondo"]),
            models.Index(fields=["captured_date", "moneda"]),
            models.Index(fields=["captured_date", "rescate"]),
            models.Index(fields=["captured_date", "perfil_inversor_key"]),
            models.Index(fields=["captured_date", "administradora_key"]),
        ]
        constraints = [
            models.UniqueConstraint(
                fields=["simbolo", "source", "captured_date"],
                name="unique_iol_fci_catalog_snapshot_per_day",
            )
        ]

    def __str__(self):
        return f"{self.simbolo} {self.captured_date} ({self.source})"


class IOLMarketUniverseSnapshot(models.Model):
    """Catalogo diario persistido de instrumentos y paneles de cotizacion expuestos por IOL."""

    pais = models.CharField(max_length=64)
    pais_key = models.CharField(max_length=64, blank=True, default="")
    instrumento = models.CharField(max_length=64)
    instrumento_key = models.CharField(max_length=64, blank=True, default="")
    panel = models.CharField(max_length=64, blank=True, default="")
    panel_key = models.CharField(max_length=64, blank=True, default="")
    source = models.CharField(max_length=32, default="iol")
    captured_at = models.DateTimeField()
    captured_date = models.DateField()
    metadata = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-captured_date", "pais", "instrumento", "panel"]
        indexes = [
            models.Index(fields=["captured_date", "pais_key"]),
            models.Index(fields=["captured_date", "instrumento_key"]),
            models.Index(fields=["captured_date", "pais_key", "instrumento_key"]),
        ]
        constraints = [
            models.UniqueConstraint(
                fields=["pais", "instrumento", "panel", "source", "captured_date"],
                name="unique_iol_market_universe_snapshot_per_day",
            )
        ]

    def __str__(self):
        panel_suffix = f" / {self.panel}" if self.panel else ""
        return f"{self.pais} / {self.instrumento}{panel_suffix} ({self.captured_date})"


class IOLMarketCoverageSnapshot(models.Model):
    """Resumen diario persistido de cobertura y frescura para cotizaciones masivas por instrumento."""

    pais = models.CharField(max_length=64)
    pais_key = models.CharField(max_length=64, blank=True, default="")
    instrumento = models.CharField(max_length=64)
    instrumento_key = models.CharField(max_length=64, blank=True, default="")
    source = models.CharField(max_length=32, default="iol_bulk_quotes")
    captured_at = models.DateTimeField()
    captured_date = models.DateField()

    total_titles = models.PositiveIntegerField(default=0)
    priced_titles = models.PositiveIntegerField(default=0)
    order_book_titles = models.PositiveIntegerField(default=0)
    volume_titles = models.PositiveIntegerField(default=0)
    active_titles = models.PositiveIntegerField(default=0)
    recent_titles = models.PositiveIntegerField(default=0)
    stale_titles = models.PositiveIntegerField(default=0)
    zero_price_titles = models.PositiveIntegerField(default=0)
    latest_quote_at = models.DateTimeField(null=True, blank=True)
    oldest_quote_at = models.DateTimeField(null=True, blank=True)
    latest_quote_age_minutes = models.PositiveIntegerField(null=True, blank=True)
    oldest_quote_age_minutes = models.PositiveIntegerField(null=True, blank=True)
    coverage_pct = models.DecimalField(max_digits=7, decimal_places=2, default=0)
    order_book_coverage_pct = models.DecimalField(max_digits=7, decimal_places=2, default=0)
    activity_pct = models.DecimalField(max_digits=7, decimal_places=2, default=0)
    freshness_status = models.CharField(max_length=16, blank=True, default="unknown")

    metadata = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-captured_date", "pais", "instrumento"]
        indexes = [
            models.Index(fields=["captured_date", "pais_key"]),
            models.Index(fields=["captured_date", "instrumento_key"]),
            models.Index(fields=["captured_date", "freshness_status"]),
        ]
        constraints = [
            models.UniqueConstraint(
                fields=["pais", "instrumento", "source", "captured_date"],
                name="unique_iol_market_coverage_snapshot_per_day",
            )
        ]

    def __str__(self):
        return f"{self.pais} / {self.instrumento} ({self.captured_date})"


class FinvizFundamentalsSnapshot(models.Model):
    """Snapshot diario normalizado de fundamentals Finviz para activos mapeables."""

    internal_symbol = models.CharField(max_length=24)
    finviz_symbol = models.CharField(max_length=24)
    source = models.CharField(max_length=32, default="finviz")
    captured_at = models.DateTimeField()
    captured_date = models.DateField()
    source_status = models.CharField(max_length=16, default="ok")
    data_quality = models.CharField(max_length=16, default="partial")
    mapped_reason = models.CharField(max_length=64, blank=True, default="")

    tipo_patrimonial = models.CharField(max_length=32, blank=True, default="")
    sector = models.CharField(max_length=64, blank=True, default="")
    country = models.CharField(max_length=64, blank=True, default="")
    strategic_bucket = models.CharField(max_length=64, blank=True, default="")

    market_cap = models.DecimalField(max_digits=22, decimal_places=2, null=True, blank=True)
    price = models.DecimalField(max_digits=18, decimal_places=6, null=True, blank=True)
    change_pct = models.DecimalField(max_digits=12, decimal_places=6, null=True, blank=True)
    volume = models.BigIntegerField(null=True, blank=True)
    beta = models.DecimalField(max_digits=12, decimal_places=6, null=True, blank=True)
    pe = models.DecimalField(max_digits=18, decimal_places=6, null=True, blank=True)
    fwd_pe = models.DecimalField(max_digits=18, decimal_places=6, null=True, blank=True)
    peg = models.DecimalField(max_digits=18, decimal_places=6, null=True, blank=True)
    ps = models.DecimalField(max_digits=18, decimal_places=6, null=True, blank=True)
    pb = models.DecimalField(max_digits=18, decimal_places=6, null=True, blank=True)
    pc = models.DecimalField(max_digits=18, decimal_places=6, null=True, blank=True)
    pfcf = models.DecimalField(max_digits=18, decimal_places=6, null=True, blank=True)
    eps_this_y = models.DecimalField(max_digits=12, decimal_places=6, null=True, blank=True)
    eps_next_y = models.DecimalField(max_digits=12, decimal_places=6, null=True, blank=True)
    eps_past_5y = models.DecimalField(max_digits=12, decimal_places=6, null=True, blank=True)
    eps_next_5y = models.DecimalField(max_digits=12, decimal_places=6, null=True, blank=True)
    sales_past_5y = models.DecimalField(max_digits=12, decimal_places=6, null=True, blank=True)
    roa = models.DecimalField(max_digits=12, decimal_places=6, null=True, blank=True)
    roe = models.DecimalField(max_digits=12, decimal_places=6, null=True, blank=True)
    roic = models.DecimalField(max_digits=12, decimal_places=6, null=True, blank=True)
    curr_r = models.DecimalField(max_digits=12, decimal_places=6, null=True, blank=True)
    quick_r = models.DecimalField(max_digits=12, decimal_places=6, null=True, blank=True)
    lt_debt_eq = models.DecimalField(max_digits=12, decimal_places=6, null=True, blank=True)
    debt_eq = models.DecimalField(max_digits=12, decimal_places=6, null=True, blank=True)
    gross_m = models.DecimalField(max_digits=12, decimal_places=6, null=True, blank=True)
    oper_m = models.DecimalField(max_digits=12, decimal_places=6, null=True, blank=True)
    profit_m = models.DecimalField(max_digits=12, decimal_places=6, null=True, blank=True)
    dividend = models.DecimalField(max_digits=12, decimal_places=6, null=True, blank=True)

    raw_payload = models.JSONField(default=dict, blank=True)
    metadata = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-captured_date", "internal_symbol"]
        indexes = [
            models.Index(fields=["captured_date", "source_status"]),
            models.Index(fields=["captured_date", "strategic_bucket"]),
            models.Index(fields=["captured_date", "sector"]),
        ]
        constraints = [
            models.UniqueConstraint(
                fields=["internal_symbol", "source", "captured_date"],
                name="unique_finviz_fundamentals_snapshot_per_day",
            )
        ]

    def __str__(self):
        return f"{self.internal_symbol} {self.captured_date} ({self.source_status})"


class FinvizSignalSnapshot(models.Model):
    """Snapshot diario resumido de ratings, news e insiders Finviz."""

    internal_symbol = models.CharField(max_length=24)
    finviz_symbol = models.CharField(max_length=24)
    source = models.CharField(max_length=32, default="finviz_signal")
    captured_at = models.DateTimeField()
    captured_date = models.DateField()
    source_status = models.CharField(max_length=16, default="ok")
    mapped_reason = models.CharField(max_length=64, blank=True, default="")

    ratings_count = models.PositiveIntegerField(default=0)
    ratings_positive_count = models.PositiveIntegerField(default=0)
    ratings_negative_count = models.PositiveIntegerField(default=0)
    ratings_neutral_count = models.PositiveIntegerField(default=0)
    analyst_score = models.DecimalField(max_digits=12, decimal_places=6, null=True, blank=True)
    analyst_signal_label = models.CharField(max_length=32, blank=True, default="")

    news_count = models.PositiveIntegerField(default=0)
    insider_buy_count = models.PositiveIntegerField(default=0)
    insider_sale_count = models.PositiveIntegerField(default=0)

    raw_payload = models.JSONField(default=dict, blank=True)
    metadata = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-captured_date", "internal_symbol"]
        indexes = [
            models.Index(fields=["captured_date", "source_status"]),
            models.Index(fields=["captured_date", "analyst_signal_label"]),
        ]
        constraints = [
            models.UniqueConstraint(
                fields=["internal_symbol", "source", "captured_date"],
                name="unique_finviz_signal_snapshot_per_day",
            )
        ]

    def __str__(self):
        return f"{self.internal_symbol} {self.captured_date} ({self.source_status})"
