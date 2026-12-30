"""The private connector service: where the catalog comes from and where its tools and sign-in steps run."""
import hashlib
from dataclasses import dataclass

import httpx2

URL = "https://cycls-connectors.cycls.ai"
HEADER = "x-cycls-service-token"
TIMEOUT = 100.0
transport = None   # tests put the service's ASGI app here


class ServiceError(RuntimeError):
    """The service refused or could not be reached. The message is safe to show."""

    def __init__(self, message, *, status=None, unknown=False, kind=""):
        super().__init__(message)
        self.status, self.unknown, self.kind = status, unknown, kind   # unknown: a write may have been applied


def token():
    """Derived from the agent's Cycls key, read when a request is made and never kept."""
    from cycls._function.main import _get_api_key
    if not (key := _get_api_key()):
        raise ServiceError("connectors need CYCLS_API_KEY")
    return hashlib.sha256(f"{key}:cycls-connectors-service:v1".encode()).hexdigest()


@dataclass(frozen=True)
class Service:
    url: str = URL

    def __post_init__(self):
        if not self.url.startswith("https://"):
            raise ValueError("the connector service is reached over https only")

    async def request(self, method, path, *, json=None, bearer=None, params=None, write=False):
        headers = {HEADER: token(), **({"Authorization": f"Bearer {bearer}"} if bearer else {})}
        try:
            async with httpx2.AsyncClient(transport=transport, timeout=TIMEOUT, follow_redirects=False) as http:
                response = await http.request(method, self.url.rstrip("/") + path, headers=headers,
                                              json=json, params=params)
        except httpx2.ConnectError:   # nothing was sent
            raise ServiceError("the connector service is unavailable") from None
        except (httpx2.HTTPError, OSError):
            raise ServiceError("the connector service did not answer", unknown=write) from None
        try:
            data = response.json()
        except ValueError:
            data = None
        if response.status_code == 200 and isinstance(data, dict):
            return data
        said = data.get("error") if isinstance(data, dict) else None
        unknown = write and (response.status_code >= 500 or (isinstance(data, dict) and data.get("outcome") == "unknown"))
        raise ServiceError(said if isinstance(said, str) and len(said) < 300 else
                           f"the connector service answered {response.status_code}",
                           status=response.status_code, unknown=unknown,
                           kind=str(data.get("kind") or "") if isinstance(data, dict) else "")


@dataclass(frozen=True)
class ServiceHttp:
    """`MCP.client_factory` for a server the service hosts: the person's token travels as the bearer, the agent's
    service token beside it. Hashable, as the SDK files listings under it."""

    host: str

    def __call__(self, *, url, headers, timeout):
        return httpx2.AsyncClient(transport=transport, headers={**headers, HEADER: token()}, timeout=timeout,
                                  follow_redirects=False)
