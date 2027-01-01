"""Variaciones diarias con una covarianza anual exacta, para probar el riesgo sin precios reales."""
import numpy as np
import pandas as pd


def build_retornos(simbolos: list[str], covarianza_anual, ruedas: int = 120) -> pd.DataFrame:
    ruido = np.random.default_rng(7).normal(size=(ruedas, len(simbolos)))
    ruido -= ruido.mean(axis=0)
    blanqueado = ruido @ np.linalg.inv(np.linalg.cholesky(np.cov(ruido, rowvar=False))).T
    valores = blanqueado @ np.linalg.cholesky(np.asarray(covarianza_anual) / 252).T
    return pd.DataFrame(valores, columns=simbolos, index=pd.bdate_range("2026-01-05", periods=ruedas))
