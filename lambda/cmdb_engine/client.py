"""Minimal CMDBuild REST (v3) client. Stdlib only, so it packages cleanly for AWS Lambda.

Auth is HTTP Basic (stateless, no session handling). Schema-changing calls need the
`CMDBuild-View: admin` header; normal card reads/writes do not.
"""
import base64
import json
import urllib.error
import urllib.parse
import urllib.request


class CmdbError(Exception):
    pass


class CmdbClient:
    def __init__(self, base_url, username, password, timeout=30):
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        token = base64.b64encode(f"{username}:{password}".encode()).decode()
        self._headers = {"Authorization": f"Basic {token}", "Content-Type": "application/json"}

    def _request(self, method, path, body=None, params=None):
        url = f"{self.base_url}/{path.lstrip('/')}"
        if params:
            url += "?" + urllib.parse.urlencode(params)
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(url, data=data, headers=self._headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                payload = json.loads(resp.read() or b"{}")
        except urllib.error.HTTPError as e:
            detail = e.read().decode(errors="replace")[:300]
            raise CmdbError(f"{method} {path} -> HTTP {e.code}: {detail}") from None
        except urllib.error.URLError as e:
            raise CmdbError(f"{method} {path} -> {e.reason}") from None
        if payload.get("success") is False:
            msgs = "; ".join(m.get("message", "") for m in payload.get("messages", []))
            raise CmdbError(f"{method} {path} failed: {msgs}")
        return payload

    # ---- cards -------------------------------------------------------
    def list_cards(self, class_name, page_size=500):
        """Return every card of a class (follows paging)."""
        cards, start = [], 0
        while True:
            p = self._request("GET", f"classes/{class_name}/cards",
                              params={"limit": page_size, "start": start})
            batch = p.get("data", [])
            cards.extend(batch)
            total = p.get("meta", {}).get("total", len(cards))
            start += page_size
            if not batch or start >= total:
                return cards

    def list_lookup_values(self, lookup_type):
        """Return [{_id, code, description, ...}] for a lookup type."""
        return self._request("GET", f"lookup_types/{urllib.parse.quote(lookup_type)}/values",
                             params={"limit": 1000})["data"]

    def create_card(self, class_name, attrs):
        return self._request("POST", f"classes/{class_name}/cards", body=attrs)["data"]

    def update_card(self, class_name, card_id, attrs):
        return self._request("PUT", f"classes/{class_name}/cards/{card_id}", body=attrs)["data"]

    def get_card(self, class_name, card_id):
        return self._request("GET", f"classes/{class_name}/cards/{card_id}")["data"]

    def delete_card(self, class_name, card_id):
        self._request("DELETE", f"classes/{class_name}/cards/{card_id}")
