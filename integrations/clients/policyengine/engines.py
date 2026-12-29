import logging
import time
from typing import Optional
from django.core.cache import cache
from decouple import config
import requests

logger = logging.getLogger(__name__)


class PolicyEngineAPIError(RuntimeError):
    """A PolicyEngine request failed. Carries the HTTP status code (when the failure
    was an HTTP error response) for diagnostics. There is no fallback endpoint: a
    failure means PolicyEngine programs are unavailable for the screen, so it is
    surfaced loudly and reported to the frontend rather than silently worked around."""

    def __init__(self, message: str, status_code: Optional[int] = None) -> None:
        super().__init__(message)
        self.status_code = status_code


def _request_failed_message(method_name: str, error: Exception) -> str:
    """Build the failure message, including PolicyEngine's response body when present.
    raise_for_status() omits the body, but that's where PE explains *why* (e.g. an
    unknown version or variable) — surface it so the error is diagnosable in Sentry."""
    body = ""
    response = getattr(error, "response", None)
    if response is not None:
        body = f" — {response.text}"
    return f"{method_name} request failed {error}{body}"


class Sim:
    method_name = ""

    def __init__(self, data) -> None:
        self.data = data

    def value(self, unit, sub_unit, variable, period):
        """
        Calculate variable at the period
        """
        raise NotImplementedError

    def members(self, unit, sub_unit):
        """
        Return a list of the members in the sub unit
        """
        raise NotImplementedError


_PE_TOKEN_CACHE_KEY = "pe_bearer_token"

_pe_client_id: str = config("POLICY_ENGINE_CLIENT_ID", "")
_pe_client_secret: str = config("POLICY_ENGINE_CLIENT_SECRET", "")
_pe_token_url = "https://policyengine.uk.auth0.com/oauth/token"


def _fetch_pe_bearer_token() -> str:
    token = cache.get(_PE_TOKEN_CACHE_KEY)
    if token is not None:
        return token

    if not _pe_client_id or not _pe_client_secret:
        raise Exception("Policy Engine client id or secret not configured")

    payload = {
        "client_id": _pe_client_id,
        "client_secret": _pe_client_secret,
        "grant_type": "client_credentials",
        "audience": "https://household.api.policyengine.org",
    }
    try:
        res = requests.post(_pe_token_url, json=payload, timeout=(5, 30))
        res.raise_for_status()
        data = res.json()
        token = data["access_token"]
        expires_in = int(data.get("expires_in", 86400))
    except requests.RequestException as e:
        raise RuntimeError(f"Failed to fetch PolicyEngine bearer token: {e}") from e
    except (ValueError, KeyError) as e:
        raise RuntimeError(f"Invalid response from PolicyEngine token endpoint") from e

    # Subtract 60s to avoid serving a token in its final seconds before expiry
    cache.set(_PE_TOKEN_CACHE_KEY, token, timeout=max(expires_in - 60, 60))
    return token


class PrivateApiSim(Sim):
    """The only PolicyEngine engine: the authenticated private household.api endpoint.

    We do NOT fall back to the public api.policyengine.org: it ignores the request
    `version` field (verified against its source — the /calculate handler reads only
    household+policy and has no version parameter), so it can silently compute against
    a different model version than the one we resolve and pin here. If this request
    fails, PolicyEngine programs are treated as unavailable for the screen (see
    calc_pe_eligibility)."""

    method_name = "Private Policy Engine API"
    pe_url = "https://household.api.policyengine.org/us/calculate"

    def __init__(self, data) -> None:
        token = _fetch_pe_bearer_token()

        headers = {
            "Authorization": f"Bearer {token}",
        }

        self.request_payload = data
        started = time.monotonic()
        status_code: Optional[int] = None
        outcome = "ok"
        try:
            res = requests.post(self.pe_url, json=data, headers=headers, timeout=(5, 30))
            status_code = res.status_code
            if res.status_code == 401:
                cache.delete(_PE_TOKEN_CACHE_KEY)
            res.raise_for_status()
            self.response_json = res.json()
        except requests.RequestException as e:
            outcome = "error"
            status_code = getattr(getattr(e, "response", None), "status_code", None)
            raise PolicyEngineAPIError(_request_failed_message(self.method_name, e), status_code) from e
        except ValueError as e:
            outcome = "error"
            raise PolicyEngineAPIError(f"{self.method_name} returned non-JSON {e}") from e
        finally:
            # One line per outbound PolicyEngine request, so calls can be counted from the
            # logs (e.g. `heroku logs` / log drain search for "pe_request"). Deliberately
            # excludes the payload: it holds household data.
            logger.info(
                "pe_request outcome=%s status=%s duration_ms=%d",
                outcome,
                status_code,
                (time.monotonic() - started) * 1000,
            )
        if "result" not in self.response_json:
            raise PolicyEngineAPIError("Missing 'result' key in Policy Engine response")
        self.data = self.response_json["result"]

    def value(self, unit, sub_unit, variable, period):
        return self.data[unit][sub_unit][variable][period]

    def members(self, unit, sub_unit):
        return self.data[unit][sub_unit]["members"]


#: The one engine eligibility is computed with. Deliberately no fallback: the public
#: api.policyengine.org ignores the request `version`, so a second engine would silently
#: compute against a different model than the one we resolve and pin.
pe_engine: type[Sim] = PrivateApiSim
