from __future__ import annotations

from datetime import timedelta
from decimal import Decimal
import time
from typing import Iterable

import pandas as pd
from django.db import transaction
from django.db.models import Count, Max
from django.utils import timezone

from apps.core.config.parametros_benchmark import ParametrosBenchmark
from apps.core.models import BenchmarkSnapshot
from apps.core.services.market_data.alpha_vantage_client import AlphaVantageClient


class BenchmarkSeriesService:
    INTERVAL_FETCHERS = {
        "daily": "fetch_daily_adjusted",
        "weekly_adjusted": "fetch_weekly_adjusted",
    }
    # Alpha Vantage rechaza mas de una consulta por segundo en el plan gratuito.
    SECONDS_BETWEEN_REQUESTS = 1.1
    STALE_DAYS = 7
    # Menos que esto refleja una racha, no el largo plazo.
    MIN_LONG_TERM_YEARS = 10
    # Un dato que tarda mas que esto en llegar no es un feriado: es un hueco en la serie.
    MAX_GAP_DAYS = {"daily": 7, "weekly_adjusted": 11}

    def __init__(self, client: AlphaVantageClient | None = None):
        self.client = client or AlphaVantageClient()

    def sync_all(self, outputsize: str = "compact") -> dict:
        results = {}
        for benchmark_key in ParametrosBenchmark.HISTORICAL_SERIES:
            try:
                results[benchmark_key] = self.sync_benchmark(benchmark_key, outputsize=outputsize)
            except Exception as exc:
                config = ParametrosBenchmark.HISTORICAL_SERIES[benchmark_key]
                results[benchmark_key] = {
                    "success": False,
                    "benchmark_key": benchmark_key,
                    "symbol": config["symbol"],
                    "provider": config["provider"],
                    "rows_received": 0,
                    "created": 0,
                    "updated": 0,
                    "error": str(exc),
                }
            time.sleep(self.SECONDS_BETWEEN_REQUESTS)
        return results

    def sync_benchmark(self, benchmark_key: str, outputsize: str = "compact") -> dict:
        config = ParametrosBenchmark.HISTORICAL_SERIES.get(benchmark_key)
        if not config:
            raise ValueError(f"Unknown historical benchmark key: {benchmark_key}")

        interval_results = {}
        created = 0
        updated = 0
        rows_received = 0
        success = True

        for position, interval in enumerate(config.get("intervals", ["daily"])):
            if position:
                time.sleep(self.SECONDS_BETWEEN_REQUESTS)
            try:
                rows = self._fetch_rows(config["symbol"], interval, outputsize=outputsize)
                created_for_interval = 0
                updated_for_interval = 0

                with transaction.atomic():
                    for row in rows:
                        _, was_created = BenchmarkSnapshot.objects.update_or_create(
                            benchmark_key=benchmark_key,
                            source=config["provider"],
                            interval=interval,
                            fecha=row["fecha"],
                            defaults={
                                "symbol": config["symbol"],
                                "close": Decimal(str(row["close"])),
                                "adjusted_close": Decimal(str(row["adjusted_close"])),
                                "volume": row["volume"],
                            },
                        )
                        if was_created:
                            created_for_interval += 1
                        else:
                            updated_for_interval += 1

                interval_results[interval] = {
                    "success": True,
                    "rows_received": len(rows),
                    "created": created_for_interval,
                    "updated": updated_for_interval,
                }
                created += created_for_interval
                updated += updated_for_interval
                rows_received += len(rows)
            except Exception as exc:
                success = False
                interval_results[interval] = {
                    "success": False,
                    "rows_received": 0,
                    "created": 0,
                    "updated": 0,
                    "error": str(exc),
                }

        return {
            "success": success,
            "benchmark_key": benchmark_key,
            "symbol": config["symbol"],
            "provider": config["provider"],
            "rows_received": rows_received,
            "created": created,
            "updated": updated,
            "intervals": interval_results,
            "error": "; ".join(
                f"{interval}: {payload['error']}"
                for interval, payload in interval_results.items()
                if not payload.get("success", True)
            ),
        }

    def get_long_term_return(self, benchmark_key: str) -> dict | None:
        """Retorno anual con dividendos desde el primer dato semanal. None si no llega a `MIN_LONG_TERM_YEARS`."""
        config = ParametrosBenchmark.HISTORICAL_SERIES[benchmark_key]
        rows = BenchmarkSnapshot.objects.filter(
            benchmark_key=benchmark_key,
            source=config["provider"],
            interval="weekly_adjusted",
            adjusted_close__gt=0,
        ).order_by("fecha")
        first, last = rows.first(), rows.last()
        if first is None:
            return None
        years = (last.fecha - first.fecha).days / 365.25
        if years < self.MIN_LONG_TERM_YEARS:
            return None
        growth = float(last.adjusted_close) / float(first.adjusted_close)
        return {"annual_return_pct": (growth ** (1 / years) - 1) * 100.0, "since": first.fecha}

    def get_dividend_levels(self, benchmark_key: str, since) -> pd.Series:
        """Cuanto suman los dividendos: precio ajustado sobre precio de cierre, por semana."""
        rows = list(
            BenchmarkSnapshot.objects.filter(
                benchmark_key=benchmark_key,
                source=ParametrosBenchmark.HISTORICAL_SERIES[benchmark_key]["provider"],
                interval="weekly_adjusted",
                fecha__gte=since,
                close__gt=0,
                adjusted_close__gt=0,
            )
            .order_by("fecha")
            .values_list("fecha", "close", "adjusted_close")
        )
        return pd.Series(
            [float(adjusted) / float(close) for _, close, adjusted in rows],
            index=pd.to_datetime([fecha for fecha, _, _ in rows]),
            dtype=float,
        )

    def build_returns(self, benchmark_key: str, dates: Iterable[pd.Timestamp], interval: str = "daily") -> pd.Series:
        normalized_dates = pd.to_datetime(list(dates))
        if len(normalized_dates) == 0:
            return pd.Series(dtype=float)

        config = ParametrosBenchmark.HISTORICAL_SERIES.get(benchmark_key)
        if not config:
            return pd.Series(dtype=float)

        snapshots = BenchmarkSnapshot.objects.filter(
            benchmark_key=benchmark_key,
            source=config["provider"],
            interval=interval,
            fecha__range=(
                (
                    normalized_dates.min() -
                    timedelta(days=self.MAX_GAP_DAYS[interval])
                ).date(),
                normalized_dates.max().date(),
            ),
        ).order_by("fecha")
        if snapshots.count() < 2:
            return pd.Series(dtype=float)

        field_name = config.get("field", "adjusted_close")
        df = pd.DataFrame(list(snapshots.values("fecha", field_name)))
        if df.empty:
            return pd.Series(dtype=float)

        df["fecha"] = pd.to_datetime(df["fecha"])
        df[field_name] = pd.to_numeric(df[field_name], errors="coerce")
        df = df.dropna(subset=[field_name]).set_index("fecha").sort_index()
        if len(df.index) < 2:
            return pd.Series(dtype=float)

        returns = df[field_name].pct_change()
        gap_days = df.index.to_series().diff().dt.days
        returns = returns.where(gap_days <= self.MAX_GAP_DAYS[interval]).dropna()
        if returns.empty:
            return pd.Series(dtype=float)

        return self._align_returns(returns, normalized_dates, interval=interval)

    @staticmethod
    def _align_returns(returns: pd.Series, dates: pd.DatetimeIndex, *, interval: str) -> pd.Series:
        """Lleva los retornos a las fechas pedidas sin repetir ninguno; sin dato queda NaN."""
        if interval == "weekly_adjusted":
            # El cierre semanal puede tener fecha de jueves o miercoles: vale para el viernes de esa semana.
            weekly = returns.groupby(returns.index.to_period("W-FRI")).last()
            return pd.Series(weekly.reindex(dates.to_period("W-FRI")).to_numpy(), index=dates)

        aligned = returns.reindex(dates)
        # Entre dos fechas pedidas puede haber varias ruedas: el retorno es el acumulado.
        for previous, date in zip(dates[:-1], dates[1:]):
            window = returns[(returns.index > previous) & (returns.index <= date)]
            if pd.notna(aligned.loc[date]) and len(window) > 1 and (date - previous).days <= 7:
                aligned.loc[date] = float((1 + window).prod() - 1)
        # Un feriado entre dos ruedas con dato no mueve el precio.
        next_gap = returns.index.to_series().shift(-1)
        for date in aligned.index[aligned.isna()]:
            position = returns.index.searchsorted(date) - 1
            if position < 0:
                continue
            following = next_gap.iloc[position]
            if pd.notna(following) and (following - returns.index[position]).days <= 7:
                aligned.loc[date] = 0.0
        return aligned

    def build_daily_returns(self, benchmark_key: str, dates: Iterable[pd.Timestamp]) -> pd.Series:
        return self.build_returns(benchmark_key, dates, interval="daily")

    def build_weekly_returns(self, benchmark_key: str, dates: Iterable[pd.Timestamp]) -> pd.Series:
        return self.build_returns(benchmark_key, dates, interval="weekly_adjusted")

    def get_status_summary(self) -> list[dict]:
        today = timezone.localdate()
        rows = []
        aggregated = {
            (row["benchmark_key"], row["interval"]): row
            for row in BenchmarkSnapshot.objects.values("benchmark_key", "interval").annotate(
                latest_date=Max("fecha"),
                rows_count=Count("id"),
            )
        }
        for benchmark_key, config in ParametrosBenchmark.HISTORICAL_SERIES.items():
            daily = aggregated.get((benchmark_key, "daily"))
            weekly = aggregated.get((benchmark_key, "weekly_adjusted"))
            rows_count = (daily["rows_count"] if daily else 0) + (weekly["rows_count"] if weekly else 0)
            latest_date = max(
                date_value
                for date_value in [daily["latest_date"] if daily else None, weekly["latest_date"] if weekly else None]
                if date_value is not None
            ) if (daily or weekly) else None
            rows.append(
                {
                    "benchmark_key": benchmark_key,
                    "symbol": config["symbol"],
                    "provider": config["provider"],
                    "latest_date": latest_date,
                    "rows_count": rows_count,
                    "daily_rows_count": daily["rows_count"] if daily else 0,
                    "daily_latest_date": daily["latest_date"] if daily else None,
                    "weekly_rows_count": weekly["rows_count"] if weekly else 0,
                    "weekly_latest_date": weekly["latest_date"] if weekly else None,
                    "is_ready": bool(
                        daily and daily["rows_count"] >= 2 and (today - daily["latest_date"]).days <= self.STALE_DAYS
                    ),
                }
            )
        return rows

    def _fetch_rows(self, symbol: str, interval: str, outputsize: str = "compact") -> list[dict]:
        fetcher_name = self.INTERVAL_FETCHERS.get(interval)
        if not fetcher_name:
            raise ValueError(f"Unsupported benchmark interval: {interval}")

        fetcher = getattr(self.client, fetcher_name)
        if interval == "daily":
            return fetcher(symbol, outputsize=outputsize)
        return fetcher(symbol)
