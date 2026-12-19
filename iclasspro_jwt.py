#!/usr/bin/env python3
"""JWT REST client for iClassPro portal enrollment (cart + checkout).

Reverse-engineered from the customer portal SPA (``/api/jwt/v1`` on
``app.iclasspro.com``). Discovery still uses the public Open API in
``iclasspro.py``; this module handles authenticated enrollment only.
"""

from __future__ import annotations

import warnings

warnings.filterwarnings("ignore", message="urllib3 v2 only supports OpenSSL")

import argparse
import json
import logging
import os
import re
import sys
from decimal import Decimal, InvalidOperation
from typing import Any, Optional
from urllib.parse import urlparse

import requests

logger = logging.getLogger(__name__)

JWT_API_BASE = "https://app.iclasspro.com/api/jwt/v1"
LOGIN_URL = f"{JWT_API_BASE}/login"
OPEN_API_BASE = "https://app.iclasspro.com/api/open/v1"

_CLASS_ID_RE = re.compile(r"/class-details/(\d+)")
_AMOUNT_RE = re.compile(
    r"[+-]?(?:[0-9]+(?:\.[0-9]+)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?"
)


class EnrollmentSkipped(Exception):
    """Intentional skip (already enrolled / in cart)."""

    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


class IClassProAPIError(RuntimeError):
    """API returned hasErrors or an unexpected HTTP status."""


def _api_message(body: Any, fallback: str = "API error") -> str:
    if isinstance(body, dict):
        return str(body.get("message") or body.get("error") or fallback)
    return fallback


def _unwrap_data(body: Any) -> Any:
    """Return ``data`` from a portal envelope; raise on ``hasErrors``."""
    if not isinstance(body, dict):
        return body
    if body.get("hasErrors"):
        errors = body.get("errors")
        data_err = (body.get("data") or {}).get("errors")
        detail = errors or data_err or body
        raise IClassProAPIError(f"{_api_message(body)}: {detail}")
    if "data" in body:
        return body["data"]
    return body


def _cart_promo_codes(cart_state: dict) -> list[str]:
    promos = cart_state.get("promoCodes")
    if not isinstance(promos, list):
        return []
    return [
        promo["code"]
        for promo in promos
        if isinstance(promo, dict) and isinstance(promo.get("code"), str)
    ]


def _has_cart_promo(cart_state: dict, promo_code: Optional[str]) -> bool:
    expected = (promo_code or "").strip().lower()
    return bool(expected) and any(
        code.strip().lower() == expected for code in _cart_promo_codes(cart_state)
    )


def _is_zero_cart_due(value: Any) -> bool:
    if isinstance(value, bool) or not isinstance(value, (int, float, str, Decimal)):
        return False
    if isinstance(value, str) and not _AMOUNT_RE.fullmatch(value.strip()):
        return False
    try:
        amount = Decimal(str(value))
    except InvalidOperation:
        return False
    return amount.is_finite() and amount == 0


class IClassProAPIClient:
    """Customer-portal JWT API (token query param, SPA-shaped payloads)."""

    def __init__(self, email: str, password: str, portal: str) -> None:
        self.email = email
        self.password = password
        self.portal = portal.strip().strip("/")
        self.token: Optional[str] = None
        self.session = requests.Session()
        self.session.headers.update(
            {
                "Accept": "application/json, text/plain, */*",
                "Content-Type": "application/json",
                "Origin": "https://portal.iclasspro.com",
                "Referer": f"https://portal.iclasspro.com/{self.portal}/",
                "User-Agent": (
                    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                    "AppleWebKit/537.36 (KHTML, like Gecko) "
                    "Chrome/120.0.0.0 Safari/537.36"
                ),
            }
        )
        self._location_ids: dict[str, int] = {}

    def login(self) -> str:
        """Authenticate; store ``access_token`` for subsequent calls."""
        logger.info("Logging in as %s (account=%s)...", self.email, self.portal)
        payload = {
            "email": self.email,
            "password": self.password,
            "type": "customer",
            "account": self.portal,
            "multipleLoginSupport": True,
        }
        resp = self.session.post(LOGIN_URL, json=payload, timeout=45)
        if resp.status_code >= 400:
            try:
                body = resp.json()
                msg = _api_message(body, resp.text)
            except ValueError:
                msg = resp.text or resp.reason
            hint = ""
            if resp.status_code == 500 and "account" in payload:
                hint = (
                    " (If credentials work in the browser, prefer "
                    "ICLASS_ENROLLMENT_DRIVER=playwright or hybrid.)"
                )
            raise RuntimeError(f"Login failed ({resp.status_code}): {msg}{hint}") from None

        body = resp.json()
        if isinstance(body, dict) and body.get("hasErrors"):
            raise RuntimeError(f"Login failed: {_api_message(body)}")

        data = _unwrap_data(body)
        token = None
        if isinstance(data, dict):
            token = data.get("access_token") or data.get("token")
        if not token and isinstance(body, dict):
            token = body.get("access_token") or body.get("token")
        if not token:
            raise RuntimeError(f"Login response contained no access_token: {body}")
        self.token = str(token)
        logger.info("Login successful.")
        return self.token

    def _request(
        self,
        method: str,
        path: str,
        *,
        json_body: Optional[dict] = None,
        params: Optional[dict] = None,
        exact_amounts: bool = False,
    ) -> Any:
        if not self.token:
            self.login()
        p = dict(params or {})
        p["token"] = self.token
        path = path if path.startswith("/") else f"/{path}"
        url = f"{JWT_API_BASE}{path}"
        resp = self.session.request(
            method, url, json=json_body, params=p, timeout=45
        )
        if resp.status_code >= 400:
            try:
                err_body = resp.json()
                msg = _api_message(err_body, resp.text)
            except ValueError:
                msg = resp.text or resp.reason
            raise IClassProAPIError(f"HTTP {resp.status_code}: {msg}")
        # Preserve the exact JSON amount used by the checkout guard.
        body = resp.json(parse_float=Decimal) if exact_amounts else resp.json()
        return _unwrap_data(body)

    def _get(
        self, path: str, params: Optional[dict] = None, *, exact_amounts: bool = False
    ) -> Any:
        return self._request("GET", path, params=params, exact_amounts=exact_amounts)

    def _post(self, path: str, payload: dict, params: Optional[dict] = None) -> Any:
        return self._request("POST", path, json_body=payload, params=params)

    def _delete(self, path: str, params: Optional[dict] = None) -> Any:
        return self._request("DELETE", path, params=params)

    def clear_cart(self, location_id: int = 1) -> None:
        """Empty the portal shopping cart (``DELETE /clear-cart``)."""
        self.select_organization(location_id)
        try:
            before = self._get("count-cart")
        except Exception:
            before = "?"
        result = self._delete("/clear-cart")
        try:
            after = self._get("count-cart")
        except Exception:
            after = "?"
        message = ""
        if isinstance(result, dict):
            message = str(result.get("message") or "")
        elif isinstance(result, str):
            message = result
        logger.info(
            "Cart cleared (count %s → %s). %s",
            before,
            after,
            message or "",
        )

    def resolve_location_id(
        self, location_name: str, *, class_detail: Optional[dict] = None
    ) -> int:
        """Resolve cart ``locationId`` (org location, not room name).

        Physical sites like \"El Segundo\" map to ``roomName`` on the class; JWT
        cart APIs use the org location id (typically ``1`` for SCAQ).
        """
        if class_detail and class_detail.get("locationId") is not None:
            return int(class_detail["locationId"])

        key = location_name.strip().lower()
        if key in self._location_ids:
            return self._location_ids[key]

        try:
            rows = self._get("locations")
            if isinstance(rows, list):
                for row in rows:
                    if isinstance(row, dict) and row.get("id") is not None:
                        name = str(row.get("name") or "").strip().lower()
                        self._location_ids[name] = int(row["id"])
        except Exception as exc:
            logger.debug("JWT locations lookup failed: %s", exc)

        if len(self._location_ids) == 1:
            return next(iter(self._location_ids.values()))

        for name, lid in self._location_ids.items():
            if key == name or key in name or name in key:
                return lid

        logger.warning(
            "Could not map location %r to a JWT location id; using 1.",
            location_name,
        )
        return 1

    def select_organization(self, location_id: int) -> None:
        """Prime org/location context (portal calls this before cart operations)."""
        self._post(
            "organizations",
            {
                "code": self.portal,
                "bundleIdentifier": None,
                "location": location_id,
            },
        )

    def _fetch_open(self, path: str, params: Optional[dict] = None) -> Any:
        slug_path = path.strip("/")
        url = f"{OPEN_API_BASE}/{slug_path}"
        resp = self.session.get(url, params=params or {}, timeout=45)
        resp.raise_for_status()
        return resp.json()

    def fetch_open_class_row(
        self,
        class_id: int,
        *,
        day_index: Optional[int] = None,
        location_filter: Optional[str] = None,
    ) -> Optional[dict]:
        """Find one class row from the public catalog by id (and optional filters)."""
        page = 1
        while page <= 50:
            params: dict[str, Any] = {"limit": 80, "page": page}
            if day_index is not None:
                params["days"] = str(day_index)
            if location_filter:
                params["q"] = location_filter
            body = self._fetch_open(f"{self.portal}/classes", params)
            rows = body.get("data") or []
            for row in rows:
                if int(row.get("id") or 0) == int(class_id):
                    return row
            total = int(body.get("totalRecords") or 0)
            if not rows or page * 80 >= total:
                break
            page += 1
        return None

    def get_class_detail(self, class_id: int, student_id: int) -> dict:
        data = self._get(
            f"classes/{class_id}", params={"selectedStudentIds": student_id}
        )
        return data if isinstance(data, dict) else {}

    def get_payment_methods(self) -> list:
        data = self._get("family-payment-method")
        if isinstance(data, list):
            return data
        if isinstance(data, dict):
            return data.get("paymentMethods") or data.get("methods") or []
        return []

    def fetch_new_cart_item(
        self,
        class_id: int,
        session_id: int,
        student_id: int,
        *,
        start_date: Optional[str] = None,
    ) -> dict:
        path = f"/new-cart-item/{class_id}/{session_id}"
        params: dict[str, Any] = {"selectedStudentIds": student_id}
        if start_date:
            params["startDate"] = start_date
        data = self._get(path, params=params)
        return data if isinstance(data, dict) else {}

    def _build_cart_item_payload(
        self,
        class_detail: dict,
        session: dict,
        student_id: int,
        cart_item_id: str,
        *,
        start_date: Optional[str] = None,
    ) -> dict:
        """Build ``newCartItems[]`` element matching the portal SPA shape."""
        class_id = int(class_detail.get("id"))
        session_id = int(session.get("id") or session.get("sessionId"))
        available = class_detail.get("availableDays") or []
        start = start_date or (available[0] if available else None)
        end = session.get("endDate") or start
        session_payload = dict(session)
        if start and not session_payload.get("nextAvailableDate"):
            session_payload["nextAvailableDate"] = start

        return {
            "cartItemId": cart_item_id,
            "objectId": class_id,
            "cartItemType": "class-enrollment",
            "enrollmentType": "active",
            "studentId": student_id,
            "sessionId": session_id,
            "sessions": [session_payload],
            "startDate": start,
            "endDate": end,
            "blocks": [],
            "addOns": [],
            "recurring": False,
            "objectName": (class_detail.get("name") or "").strip(),
        }

    @staticmethod
    def _cart_errors(data: Any) -> list:
        if not isinstance(data, dict):
            return []
        out: list = []
        for entry in data.get("errors") or []:
            if entry:
                out.append(entry)
        for entry in data.get("cartItems") or []:
            if isinstance(entry, dict) and entry.get("errors"):
                out.append(entry)
        if data.get("success") is False and not out:
            out.append({"message": "cart operation failed"})
        return out

    @staticmethod
    def _format_cart_errors(errors: list) -> str:
        parts = []
        for entry in errors:
            if isinstance(entry, dict):
                if entry.get("errors"):
                    parts.extend(str(x) for x in entry["errors"])
                elif entry.get("message"):
                    parts.append(str(entry["message"]))
            else:
                parts.append(str(entry))
        return "; ".join(parts) or "Cart API rejected the item."

    def add_session_to_cart(
        self,
        class_id: int,
        session_id: int,
        student_id: int,
        location_id: int,
        *,
        class_detail: Optional[dict] = None,
        start_date: Optional[str] = None,
    ) -> None:
        """Validate and add one session — mirrors portal Enroll → Add to Cart."""
        logger.info(
            "Adding to cart: class=%s session=%s student=%s location=%s",
            class_id,
            session_id,
            student_id,
            location_id,
        )
        detail = class_detail or self.get_class_detail(class_id, student_id)
        sessions = detail.get("sessions") or []
        session = next(
            (s for s in sessions if int(s.get("id") or s.get("sessionId") or 0) == int(session_id)),
            sessions[0] if sessions else None,
        )
        if not session:
            raise ValueError(f"No session {session_id} on class {class_id}")

        self.select_organization(location_id)
        draft = self.fetch_new_cart_item(
            class_id, session_id, student_id, start_date=start_date
        )
        cart_item_id = draft.get("cartItemId")
        if not cart_item_id:
            raise RuntimeError(f"new-cart-item returned no cartItemId: {draft}")

        cart_item = self._build_cart_item_payload(
            detail, session, student_id, str(cart_item_id), start_date=start_date
        )
        body = {
            "newCartItems": [cart_item],
            "locationId": location_id,
            "guestCheckoutKey": None,
        }
        validated = self._post("/validate-cart-item", body)
        val_errors = self._cart_errors(validated)
        if val_errors:
            msg = self._format_cart_errors(val_errors)
            if "already" in msg.lower() or "conflicting enrollment" in msg.lower():
                raise EnrollmentSkipped(msg)
            raise IClassProAPIError(msg)

        added = self._post("/add-cart-item", body)
        add_errors = self._cart_errors(added)
        if add_errors or (isinstance(added, dict) and added.get("success") is False):
            msg = self._format_cart_errors(add_errors)
            if "already" in msg.lower() or "conflicting enrollment" in msg.lower():
                raise EnrollmentSkipped(msg)
            raise IClassProAPIError(msg or "add-cart-item failed.")

        logger.info("Cart item added (class=%s, session=%s).", class_id, session_id)

    def apply_promo_code(self, code: str, *, location_id: int = 1) -> None:
        """Apply a cart promo (portal SPA: ``promoCode`` + empty ``promoCodes``)."""
        raw = code.strip()
        if not raw:
            return
        self.select_organization(location_id)
        logger.info("Applying promo code...")
        last_error: Optional[Exception] = None
        # Portal sends lowercase promoCode and promoCodes: [] (not [code]).
        for variant in dict.fromkeys((raw.lower(), raw)):
            try:
                self._post(
                    "/add-promo-code",
                    {"promoCode": variant, "promoCodes": []},
                )
                cart_state = self.validate_cart(location_id)
                if _has_cart_promo(cart_state, raw):
                    due = cart_state.get("totalCartDueAmount")
                    logger.info(
                        "Promo applied (cart due=%s).", due if due is not None else "?"
                    )
                    return
                raise IClassProAPIError(
                    "Requested promo is not applied: "
                    f"promoCodes={_cart_promo_codes(cart_state)!r}, "
                    f"totalCartDueAmount={cart_state.get('totalCartDueAmount')!r}."
                )
            except Exception as exc:
                last_error = exc
        if last_error:
            raise last_error

    def validate_cart(self, location_id: int, *, exact_amounts: bool = False) -> dict:
        data = self._get(f"/validate-cart/{location_id}", exact_amounts=exact_amounts)
        return data if isinstance(data, dict) else {}

    def checkout(
        self,
        location_id: int,
        *,
        payment_method_id: Optional[int] = None,
        promo_code: Optional[str] = None,
        complete_transaction: bool = True,
    ) -> dict:
        """Submit checkout; require a matching promo and zero due if supplied."""
        if not complete_transaction:
            logger.info("Dry-run: skipping process-cart (complete_transaction=False).")
            return {
                "dry_run": True,
                "message": "Transaction not submitted (dry-run mode).",
            }

        promo_supplied = promo_code is not None and promo_code != ""
        if not promo_supplied:
            cart_state = self.validate_cart(location_id)

        if payment_method_id is None:
            methods = self.get_payment_methods()
            if methods:
                payment_method_id = methods[0].get("id")

        if promo_supplied:
            # Re-read after the promo and any other API calls, just before submit.
            try:
                cart_state = self.validate_cart(location_id, exact_amounts=True)
            except Exception as exc:
                raise IClassProAPIError(
                    f"Checkout aborted for location {location_id}: cart could not be "
                    f"verified ({type(exc).__name__}). Transaction not submitted."
                ) from None
            due = cart_state.get("totalCartDueAmount")
            promo_matches = _has_cart_promo(cart_state, promo_code)
            if not promo_matches or not _is_zero_cart_due(due):
                raise IClassProAPIError(
                    f"Checkout aborted for location {location_id}: expected the requested "
                    "promo and exactly $0.00 due; "
                    f"promo_matches={promo_matches}, promoCodes={_cart_promo_codes(cart_state)!r}, "
                    f"totalCartDueAmount={due!r}. Transaction not submitted."
                )
            payment_total = payment_amount = 0
        else:
            payment_total = cart_state.get("paymentTotal") or cart_state.get("total") or 0
            payment_amount = cart_state.get("paymentAmount") or payment_total

        transaction_id = cart_state.get("transactionId") or cart_state.get(
            "TransactionId"
        )
        payload: dict[str, Any] = {
            "useCardOnFile": True,
            "paymentAmount": payment_amount,
            "paymentTotal": payment_total,
            "useAccountCredit": False,
        }
        if transaction_id is not None:
            payload["transactionId"] = transaction_id
            payload["TransactionId"] = transaction_id
        if payment_method_id is not None:
            payload["paymentMethodId"] = payment_method_id

        logger.info(
            "Submitting process-cart (location=%s, transactionId=%s)...",
            location_id,
            transaction_id,
        )
        result = self._post(f"/process-cart/{location_id}", payload)
        return result if isinstance(result, dict) else {"result": result}


def _parse_class_id_from_url(url: str) -> Optional[int]:
    m = _CLASS_ID_RE.search(url or "")
    return int(m.group(1)) if m else None


def _session_id_from_open_row(row: dict) -> Optional[int]:
    sessions = row.get("sessions") or []
    if not sessions:
        return None
    first = sessions[0]
    if isinstance(first, dict):
        sid = first.get("id") or first.get("sessionId")
    else:
        sid = first
    try:
        return int(sid) if sid is not None else None
    except (TypeError, ValueError):
        return None


def enroll_from_schedule(
    client: IClassProAPIClient,
    schedule: list,
    student_id: int,
    *,
    promo_code: Optional[str] = None,
    complete_transaction: bool = False,
) -> tuple[list, Optional[dict]]:
    """Add each schedule row to the cart, then checkout once for its location."""
    from iclasspro import DAY_TO_QUERY_INDEX

    summary: list = []
    added_by_location: dict[int, int] = {}

    for entry in schedule:
        location = (entry.get("Location") or entry.get("location") or "").strip()
        time_str = (entry.get("Time") or entry.get("time") or "").strip()
        day = (entry.get("Day") or entry.get("day") or "").strip()
        label = f"{location} {day} {time_str}".strip()
        result: dict[str, Any] = {
            "label": label,
            "location": location,
            "time": time_str,
            "day": day,
        }

        try:
            class_url = str(entry.get("url") or "").strip()
            class_id = _parse_class_id_from_url(class_url)

            day_idx = DAY_TO_QUERY_INDEX.get(day.lower())
            if class_id is None and day_idx is not None:
                open_row = _match_open_catalog_row(client, location, time_str, day_idx)
                if open_row:
                    class_id = int(open_row["id"])

            if class_id is None:
                raise ValueError(f"No class found for {label}")

            detail = client.get_class_detail(class_id, student_id)
            location_id = client.resolve_location_id(location, class_detail=detail)
            sessions = detail.get("sessions") or []
            if not sessions:
                raise ValueError(f"No sessions found for class {class_id}")
            sess = sessions[0]
            session_id = int(sess.get("id") or sess.get("sessionId"))
            available = detail.get("availableDays") or []
            start_date = (
                (available[0] if available else None)
                or sess.get("startDate")
                or detail.get("transferDate")
            )

            client.add_session_to_cart(
                class_id,
                session_id,
                student_id,
                location_id,
                class_detail=detail,
                start_date=start_date,
            )
            added_by_location[location_id] = added_by_location.get(location_id, 0) + 1
            result["status"] = "Success"
            result["details"] = "Added to cart"

        except EnrollmentSkipped as exc:
            result["status"] = "Skipped"
            result["details"] = exc.reason
        except Exception as exc:
            logger.error("Failed for %s: %s", label, exc)
            result["status"] = "Failed"
            result["details"] = str(exc)

        summary.append(result)

    checkout_result: Optional[dict] = None
    if added_by_location:
        if complete_transaction:
            checkout_results = []
            for loc_id in added_by_location:
                if promo_code:
                    client.apply_promo_code(promo_code, location_id=loc_id)
                checkout_results.append(
                    client.checkout(
                        loc_id, promo_code=promo_code, complete_transaction=True
                    )
                )
            checkout_result = (
                checkout_results[0] if len(checkout_results) == 1 else checkout_results
            )
        else:
            loc_id = next(iter(added_by_location))
            if promo_code:
                client.apply_promo_code(promo_code, location_id=loc_id)
            cart_state = client.validate_cart(loc_id)
            checkout_result = {
                "dry_run": True,
                "message": "Transaction not submitted (dry-run mode).",
                "cart_total_due": cart_state.get("totalCartDueAmount"),
                "cart_items": len(cart_state.get("cartItems") or []),
                "promo_codes": _cart_promo_codes(cart_state),
            }

    return summary, checkout_result


def clear_cart_before_enrollment(
    email: str,
    password: str,
    portal: Optional[str] = None,
    schedule: Optional[list] = None,
) -> None:
    """Log in via JWT and empty the cart before Playwright or API enrollment."""
    portal_slug = (portal or "").strip() or _default_portal_slug()
    client = IClassProAPIClient(email, password, portal_slug)
    try:
        client.login()
    except Exception as exc:
        logger.warning("Skipping cart clear (login failed): %s", exc)
        return

    location_id = 1
    if schedule:
        first = schedule[0] if isinstance(schedule[0], dict) else {}
        loc = (first.get("Location") or first.get("location") or "").strip()
        if loc:
            try:
                location_id = client.resolve_location_id(loc)
            except Exception as exc:
                logger.debug("Location resolve for cart clear failed: %s", exc)

    try:
        client.clear_cart(location_id)
    except Exception as exc:
        logger.warning("Could not clear cart before enrollment (continuing): %s", exc)


def _match_open_catalog_row(
    client: IClassProAPIClient,
    location: str,
    time_str: str,
    day_index: int,
) -> Optional[dict]:
    """Match schedule row against Open API catalog (same shape as discovery)."""
    from iclasspro import _normalize_open_time, _open_api_fetch_classes_all

    rows = _open_api_fetch_classes_all(client.portal)
    loc_l = location.lower()
    want_time = _normalize_open_time(time_str)
    for row in rows:
        sched_list = row.get("schedule") or []
        if not sched_list:
            continue
        sched = sched_list[0]
        day_num = int(sched.get("dayNumber") or 0)
        if day_num != day_index:
            continue
        row_time = _normalize_open_time(str(sched.get("startTime") or ""))
        name = (row.get("name") or "").lower()
        if want_time != row_time:
            continue
        if loc_l not in name:
            continue
        return row
    return None


def _setup_enrollment_logging(log_file: str = "iclasspro.log") -> None:
    root_logger = logging.getLogger()
    root_logger.setLevel(logging.INFO)
    formatter = logging.Formatter(
        "%(asctime)s - %(levelname)s - %(message)s", datefmt="%Y-%m-%d %H:%M:%S"
    )
    for handler in root_logger.handlers[:]:
        root_logger.removeHandler(handler)
    file_handler = logging.FileHandler(log_file, mode="w")
    file_handler.setFormatter(formatter)
    root_logger.addHandler(file_handler)
    stream_handler = logging.StreamHandler(sys.stdout)
    stream_handler.setFormatter(formatter)
    root_logger.addHandler(stream_handler)


def _api_summary_to_report_rows(summary: list) -> list:
    return [
        {
            "class": {
                "day": row.get("day", ""),
                "time": row.get("time", ""),
                "location": row.get("location", ""),
            },
            "status": row.get("status", "Unknown"),
            "error": row.get("details", "") if row.get("status") != "Success" else "",
        }
        for row in summary
    ]


def _finalize_api_enrollment_run(
    args: argparse.Namespace,
    summary: list,
    *,
    run_started_at: str,
    main_exception: Optional[Exception] = None,
    log_file: str = "iclasspro.log",
) -> None:
    from datetime import datetime, timezone

    summary_data = _api_summary_to_report_rows(summary)
    report_path = getattr(args, "report_path", None) or os.getenv(
        "ICLASS_RUN_REPORT", "run_report.json"
    )
    try:
        counts = {
            "total": len(summary_data),
            "success": sum(1 for r in summary_data if r.get("status") == "Success"),
            "skipped": sum(1 for r in summary_data if r.get("status") == "Skipped"),
            "failed": sum(1 for r in summary_data if r.get("status") == "Failed"),
        }
        report = {
            "mode": "enrollment",
            "driver": "api",
            "started_at": run_started_at,
            "finished_at": datetime.now(timezone.utc).isoformat(),
            "base_url": getattr(args, "base_url", None),
            "schedule_path": getattr(args, "schedule", None),
            "complete_transaction": (
                args.complete_transaction and not args.dry_run
            ),
            "summary": counts,
            "results": summary_data,
            "critical_error": str(main_exception) if main_exception else None,
        }
        with open(report_path, "w", encoding="utf-8") as rf:
            json.dump(report, rf, indent=2)
        logger.info("Run report written to %s.", report_path)
    except Exception as report_err:
        logger.warning("Failed to write run report: %s", report_err)

    if getattr(args, "send_email", False):
        logger.info("Email sending is enabled. Checking credentials...")
        to_addr = args.email
        from_addr = args.email
        app_password = os.getenv("ICLASS_EMAIL_APP_PASSWORD")
        smtp_server = os.getenv("ICLASS_SMTP_SERVER")
        smtp_port = int(os.getenv("ICLASS_SMTP_PORT", "587"))
        if all([to_addr, from_addr, app_password, smtp_server]):
            from iclasspro import send_log_email

            send_log_email(
                log_file,
                to_addr,
                from_addr,
                app_password,
                smtp_server,
                smtp_port,
                summary_data=summary_data,
            )
        else:
            logger.warning(
                "Cannot send log email. Missing one or more required environment variables."
            )


def run_api_enrollment(args: argparse.Namespace) -> int:
    """JWT enrollment entry (called from ``iclasspro.py --driver api``)."""
    if not all([args.email, args.password, args.student_id]):
        logger.error(
            "Missing required environment variables or arguments: "
            "ICLASS_EMAIL, ICLASS_PASSWORD, ICLASS_STUDENT_ID"
        )
        return 1
    if not args.schedule:
        logger.error("--schedule required for enrollment.")
        return 1

    log_file = "iclasspro.log"
    _setup_enrollment_logging(log_file)

    from datetime import datetime, timezone

    run_started_at = datetime.now(timezone.utc).isoformat()
    logger.info("Starting iClassPro API enrollment for email: %s", args.email)
    logger.info("Student ID: %s", args.student_id)
    logger.info(
        "Send email enabled (effective): %s", bool(getattr(args, "send_email", False))
    )

    portal_slug = args.portal or _default_portal_slug()
    summary: list = []
    checkout_result: Optional[dict] = None
    main_exception: Optional[Exception] = None
    exit_code = 1

    try:
        try:
            student_id = int(args.student_id)
        except (TypeError, ValueError):
            logger.error("Invalid student ID: %r", args.student_id)
            return 1

        try:
            with open(args.schedule, encoding="utf-8") as fh:
                schedule = json.load(fh)
        except OSError as exc:
            logger.error("Could not read schedule %r: %s", args.schedule, exc)
            return 1

        if not schedule:
            logger.error("Schedule is empty.")
            return 1

        client = IClassProAPIClient(args.email, args.password, portal_slug)
        try:
            client.login()
        except Exception as exc:
            logger.error("Login failed: %s", exc)
            logger.error(
                "Use Playwright for enrollment if JWT login fails: "
                "ICLASS_ENROLLMENT_DRIVER=playwright in .env or the dashboard driver dropdown."
            )
            return 1

        clear_cart_before_enrollment(
            args.email, args.password, portal_slug, schedule=schedule
        )

        effective_complete = args.complete_transaction and not args.dry_run
        if args.dry_run and args.complete_transaction:
            logger.info("Dry-run flag enabled; overriding complete-transaction.")

        logger.info(
            "API enrollment: %d class(es), complete_transaction=%s",
            len(schedule),
            effective_complete,
        )

        summary, checkout_result = enroll_from_schedule(
            client,
            schedule,
            student_id,
            promo_code=args.promo_code or None,
            complete_transaction=effective_complete,
        )

        print("\n=== Enrollment Run Report ===")
        for row in summary:
            icon = {"Success": "\u2714", "Skipped": "\u27f3", "Failed": "\u2718"}.get(
                row.get("status"), "?"
            )
            print(f"  {icon} [{row.get('status', '?'):8s}] {row.get('label', '')}")
            if row.get("details") and row.get("status") != "Success":
                print(f"             {row['details']}")

        if checkout_result is not None:
            print("\n=== Checkout ===")
            print(json.dumps(checkout_result, indent=2, default=str)[:2000])

        failed = sum(1 for r in summary if r.get("status") == "Failed")
        print(
            f"\nSummary: "
            f"{sum(1 for r in summary if r.get('status') == 'Success')} added, "
            f"{sum(1 for r in summary if r.get('status') == 'Skipped')} skipped, "
            f"{failed} failed."
        )
        exit_code = 0 if failed == 0 else 1
    except Exception as exc:
        main_exception = exc
        logger.critical("A critical error occurred: %s", exc)
    finally:
        _finalize_api_enrollment_run(
            args,
            summary,
            run_started_at=run_started_at,
            main_exception=main_exception,
            log_file=log_file,
        )

    return exit_code


def _default_portal_slug() -> str:
    env_portal = (os.getenv("ICLASS_PORTAL") or "").strip()
    if env_portal:
        return env_portal
    base = (os.getenv("ICLASS_BASE_URL") or "").strip()
    if base:
        try:
            path = urlparse(base).path.strip("/")
            if path:
                return path.split("/")[0]
        except Exception:
            pass
    return "scaq"


def main() -> int:
    """CLI probe: ``python -m iclasspro_jwt --email ... --password ...``."""
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(message)s",
        datefmt="%H:%M:%S",
    )
    from dotenv import load_dotenv

    load_dotenv(override=True)
    parser = argparse.ArgumentParser(description="iClassPro JWT API probe")
    parser.add_argument("--email", default=os.getenv("ICLASS_EMAIL"))
    parser.add_argument("--password", default=os.getenv("ICLASS_PASSWORD"))
    parser.add_argument("--portal", default=os.getenv("ICLASS_PORTAL") or _default_portal_slug())
    parser.add_argument("--student-id", type=int, default=os.getenv("ICLASS_STUDENT_ID"))
    parser.add_argument("--schedule", default=os.getenv("ICLASS_SCHEDULE"))
    parser.add_argument("--promo-code", default=os.getenv("ICLASS_PROMO_CODE", ""))
    parser.add_argument("--complete-transaction", action="store_true")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    if not args.student_id:
        logger.error("--student-id required")
        return 1
    return run_api_enrollment(args)


if __name__ == "__main__":
    raise SystemExit(main())
