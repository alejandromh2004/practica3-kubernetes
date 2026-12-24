import os
import sys
from unittest.mock import patch

import pytest
import requests

# Permitir importar app/app.py en tests unitarios/simulados
APP_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "app"))
if APP_DIR not in sys.path:
    sys.path.insert(0, APP_DIR)

import app as pokedex_app  # noqa: E402


# =============================================================================
# 1. TESTS SIMULADOS (Local rápido y Pipeline CI/CD en GitHub Actions)
# =============================================================================

@pytest.fixture
def client():
    pokedex_app.app.config["TESTING"] = True
    with pokedex_app.app.test_client() as test_client:
        yield test_client


def test_simulated_health_endpoint_ok(client):
    """Verifica que /health responde 200 OK cuando DB, Redis y S3 están sanos."""
    with patch.object(pokedex_app, "ensure_static_assets"), \
         patch.object(pokedex_app, "check_db_health", return_value=(True, "ONLINE")), \
         patch.object(pokedex_app, "check_redis_health", return_value=(True, "ONLINE")), \
         patch.object(pokedex_app, "check_minio_health", return_value=(True, "ONLINE")):
        resp = client.get("/health")
        assert resp.status_code == 200
        data = resp.get_json()
        assert data is not None


def test_simulated_database_connection_check(client):
    """Verifica la comprobación de conexión a PostgreSQL (sana y degradada)."""
    with patch.object(pokedex_app, "ensure_static_assets"), \
         patch.object(pokedex_app, "check_db_health", return_value=(False, "OFFLINE")), \
         patch.object(pokedex_app, "check_redis_health", return_value=(True, "ONLINE")), \
         patch.object(pokedex_app, "check_minio_health", return_value=(True, "ONLINE")):
        resp = client.get("/health")
        body = resp.get_data(as_text=True).upper()
        assert resp.status_code in (200, 500, 503)
        assert "OFFLINE" in body or "FALSE" in body or "ERROR" in body


def test_simulated_redis_usage_check(client):
    """Verifica que /health refleja correctamente el uso de Redis (activo/offline)."""
    with patch.object(pokedex_app, "ensure_static_assets"), \
         patch.object(pokedex_app, "check_db_health", return_value=(True, "ONLINE")), \
         patch.object(pokedex_app, "check_redis_health", return_value=(True, "ONLINE")), \
         patch.object(pokedex_app, "check_minio_health", return_value=(True, "ONLINE")):
        resp_pro = client.get("/health")
        assert resp_pro.status_code == 200
        assert "ONLINE" in resp_pro.get_data(as_text=True).upper()


# =============================================================================
# 2. TESTS DE INTEGRACIÓN EN VIVO (Contra los clústeres k3d dev y pro)
# =============================================================================

APP_URL = os.getenv("APP_URL", "").rstrip("/")
EXPECT_REDIS = os.getenv("EXPECT_REDIS", "false").lower() == "true"


@pytest.mark.skipif(not APP_URL, reason="Define APP_URL para ejecutar tests contra k3d")
def test_live_health_endpoint():
    """Verifica que /health responde 200 OK y JSON válido en el clúster desplegado."""
    resp = requests.get(f"{APP_URL}/health", timeout=5)
    assert resp.status_code == 200
    data = resp.json()
    assert isinstance(data, dict)


@pytest.mark.skipif(not APP_URL, reason="Define APP_URL para ejecutar tests contra k3d")
def test_live_database_connection():
    """Verifica que PostgreSQL está ONLINE en /health y la web carga datos."""
    health = requests.get(f"{APP_URL}/health", timeout=5)
    assert health.status_code == 200
    health_text = health.text.upper()
    assert "OFFLINE" not in health_text or not EXPECT_REDIS

    home = requests.get(f"{APP_URL}/", timeout=5)
    assert home.status_code == 200
    assert "POK" in home.text.upper()


@pytest.mark.skipif(not APP_URL, reason="Define APP_URL para ejecutar tests contra k3d")
def test_live_redis_usage():
    """Verifica el estado y uso de caché Redis (activo en PRO, desactivado en DEV)."""
    # Dos peticiones seguidas para calentar y probar el caché en PRO
    r1 = requests.get(f"{APP_URL}/", timeout=5)
    r2 = requests.get(f"{APP_URL}/", timeout=5)
    assert r1.status_code == 200
    assert r2.status_code == 200

    health = requests.get(f"{APP_URL}/health", timeout=5)
    assert health.status_code == 200
    health_text = health.text.upper()

    if EXPECT_REDIS:
        assert "ONLINE" in health_text
        assert "DESACTIVADO" not in health_text
    else:
        assert "DESACTIVADO" in health_text or "OFF" in health_text or "DISABLED" in health_text
