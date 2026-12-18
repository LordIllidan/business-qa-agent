"""Demo shop: a small business application to practise on (standard library only).

It implements docs/requirements.md - with a few deliberate defects, so a run has something
to find. Do not fix them: the CI demo and the README rely on them. State is in memory.
"""

from __future__ import annotations

import html
import os
import re
import secrets
from dataclasses import dataclass, field
from decimal import Decimal
from http import HTTPStatus
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

PRODUCTS = {
    "kubek": ("Kubek firmowy", Decimal("50.00")),
    "koszulka": ("Koszulka", Decimal("79.90")),
    "plecak": ("Plecak miejski", Decimal("189.00")),
    "notes": ("Notes A5", Decimal("19.99")),
}
DELIVERY = {"kurier": ("Kurier", Decimal("15.00")), "paczkomat": ("Paczkomat", Decimal("9.99")), "odbior": ("Odbiór osobisty", Decimal("0"))}
FREE_COURIER_FROM = Decimal("200.00")
DISCOUNTS = {"RABAT10": Decimal("0.10")}
POSTAL_RE = re.compile(r"^\d{2}-\d{3}$")


@dataclass
class User:
    email: str
    password: str
    name: str
    admin: bool = False


@dataclass
class Cart:
    items: dict[str, int] = field(default_factory=dict)
    discounts: list[str] = field(default_factory=list)

    def subtotal(self) -> Decimal:
        return sum((PRODUCTS[p][1] * q for p, q in self.items.items()), Decimal("0"))

    def total(self) -> Decimal:
        total = self.subtotal()
        for code in self.discounts:  # DEFECT 1: a code applied twice discounts twice
            total -= (total * DISCOUNTS[code]).quantize(Decimal("0.01"))
        return total


@dataclass
class Order:
    id: int
    email: str
    lines: list[tuple[str, int]]
    goods: Decimal
    delivery: str
    delivery_cost: Decimal
    address: str
    status: str = "Nowe"

    @property
    def total(self) -> Decimal:
        return self.goods + self.delivery_cost


USERS = {
    "anna@example.test": User("anna@example.test", os.environ.get("DEMO_CUSTOMER_PASSWORD", "Klient123!"), "Anna Nowak"),
    "admin@example.test": User("admin@example.test", os.environ.get("DEMO_ADMIN_PASSWORD", "Admin123!"), "Administrator", True),
}
SESSIONS: dict[str, str] = {}
CARTS: dict[str, Cart] = {}
ORDERS: list[Order] = []

STYLE = """
body{font-family:system-ui,sans-serif;max-width:860px;margin:1rem auto;padding:0 1rem;color:#222}
nav{display:flex;gap:1rem;padding:.5rem 0;border-bottom:1px solid #ccc;margin-bottom:1rem}
table{border-collapse:collapse;width:100%}td,th{border-bottom:1px solid #eee;padding:.4rem;text-align:left}
.error{color:#b00020}.ok{color:#1b5e20}label{display:block;margin:.5rem 0}
"""


def money(value: Decimal) -> str:
    return f"{value:.2f} zł".replace(".", ",")


def page(title: str, body: str, user: User | None) -> bytes:
    links = '<a href="/products">Produkty</a>'
    if user:
        links += ' <a href="/cart">Koszyk</a> <a href="/orders">Moje zamówienia</a>'
        if user.admin:
            links += ' <a href="/admin/orders">Panel administratora</a>'
        links += f' <span>Zalogowano: {html.escape(user.name)}</span> <a href="/logout">Wyloguj</a>'
    else:
        links += ' <a href="/login">Zaloguj</a>'
    doc = (
        f'<!doctype html><html lang="pl"><head><meta charset="utf-8"><title>{html.escape(title)} - Demo Shop</title>'
        f"<style>{STYLE}</style></head><body><nav>{links}</nav><main><h1>{html.escape(title)}</h1>{body}</main></body></html>"
    )
    return doc.encode()


class Handler(BaseHTTPRequestHandler):
    server_version = "DemoShop/1.0"

    # --- plumbing -------------------------------------------------------------------------
    def log_message(self, fmt: str, *args: object) -> None:
        if os.environ.get("DEMO_LOG"):
            super().log_message(fmt, *args)

    def user(self) -> User | None:
        cookie = SimpleCookie(self.headers.get("Cookie", ""))
        sid = cookie["sid"].value if "sid" in cookie else ""
        return USERS.get(SESSIONS.get(sid, ""))

    def form(self) -> dict[str, str]:
        length = int(self.headers.get("Content-Length") or 0)
        data = parse_qs(self.rfile.read(length).decode(), keep_blank_values=True)
        return {k: v[-1].strip() for k, v in data.items()}

    def send(self, body: bytes, status: HTTPStatus = HTTPStatus.OK, headers: dict[str, str] | None = None) -> None:
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        for key, value in (headers or {}).items():
            self.send_header(key, value)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def redirect(self, location: str, headers: dict[str, str] | None = None) -> None:
        self.send(b"", HTTPStatus.SEE_OTHER, {"Location": location, **(headers or {})})

    def require_user(self) -> User | None:
        user = self.user()
        if not user:
            self.redirect("/login?next=" + urlsplit(self.path).path)
        return user

    # --- routing --------------------------------------------------------------------------
    def do_GET(self) -> None:  # noqa: N802
        path = urlsplit(self.path).path
        routes = {
            "/": lambda: self.redirect("/products"),
            "/login": self.login_form,
            "/logout": self.logout,
            "/products": self.products,
            "/cart": self.cart,
            "/checkout": self.checkout_form,
            "/orders": self.orders,
            "/admin/orders": self.admin_orders,
            "/healthz": lambda: self.send(b"ok"),
        }
        if path in routes:
            routes[path]()
        elif match := re.fullmatch(r"/orders/(\d+)", path):
            self.order(int(match.group(1)))
        else:
            self.send(page("Nie znaleziono", "<p>Strona nie istnieje.</p>", self.user()), HTTPStatus.NOT_FOUND)

    def do_POST(self) -> None:  # noqa: N802
        routes = {
            "/login": self.login,
            "/cart/add": self.cart_add,
            "/cart/update": self.cart_update,
            "/cart/remove": self.cart_remove,
            "/cart/discount": self.cart_discount,
            "/checkout": self.checkout,
            "/admin/cancel": self.admin_cancel,
            "/admin/purge": self.admin_purge,
        }
        handler = routes.get(urlsplit(self.path).path)
        if handler:
            handler()
        else:
            self.send(page("Nie znaleziono", "", self.user()), HTTPStatus.NOT_FOUND)

    # --- auth -----------------------------------------------------------------------------
    def login_form(self, error: str = "") -> None:
        nxt = html.escape(parse_qs(urlsplit(self.path).query).get("next", ["/products"])[0])
        body = (
            (f'<p class="error" role="alert">{error}</p>' if error else "")
            + f'<form method="post" action="/login"><input type="hidden" name="next" value="{nxt}">'
            '<label>E-mail <input name="email" type="email" required></label>'
            '<label>Hasło <input name="password" type="password" required></label>'
            "<button>Zaloguj się</button></form>"
        )
        self.send(page("Logowanie", body, None), HTTPStatus.OK if not error else HTTPStatus.UNAUTHORIZED)

    def login(self) -> None:
        data = self.form()
        user = USERS.get(data.get("email", "").lower())
        if not user or user.password != data.get("password"):
            self.login_form("Nieprawidłowy e-mail lub hasło.")
            return
        sid = secrets.token_urlsafe(16)
        SESSIONS[sid] = user.email
        target = data.get("next") or "/products"
        self.redirect(target if target.startswith("/") else "/products", {"Set-Cookie": f"sid={sid}; HttpOnly; Path=/; SameSite=Lax"})

    def logout(self) -> None:
        self.redirect("/products", {"Set-Cookie": "sid=; Max-Age=0; Path=/"})

    # --- catalogue and cart ---------------------------------------------------------------
    def products(self) -> None:
        rows = "".join(
            f"<tr><td>{name}</td><td>{money(price)}</td><td><form method='post' action='/cart/add'>"
            f"<input type='hidden' name='product' value='{pid}'><button aria-label='Dodaj do koszyka: {name}'>"
            "Dodaj do koszyka</button></form></td></tr>"
            for pid, (name, price) in PRODUCTS.items()
        )
        self.send(page("Produkty", f"<table><tr><th>Produkt</th><th>Cena</th><th></th></tr>{rows}</table>", self.user()))

    def cart_add(self) -> None:
        user = self.require_user()
        if not user:
            return
        product = self.form().get("product", "")
        if product in PRODUCTS:
            cart = CARTS.setdefault(user.email, Cart())
            cart.items[product] = min(cart.items.get(product, 0) + 1, 10)
        self.redirect("/cart")

    def cart(self, message: str = "", error: str = "") -> None:
        user = self.require_user()
        if not user:
            return
        cart = CARTS.setdefault(user.email, Cart())
        if not cart.items:
            self.send(page("Koszyk", '<p>Koszyk jest pusty. <a href="/products">Przejdź do produktów</a></p>', user))
            return
        rows = "".join(
            f"<tr><td>{PRODUCTS[p][0]}</td><td>{money(PRODUCTS[p][1])}</td><td>"
            f"<form method='post' action='/cart/update'><input type='hidden' name='product' value='{p}'>"
            f"<label>Ilość: {PRODUCTS[p][0]} <input name='quantity' type='number' min='1' value='{q}'></label>"
            "<button>Aktualizuj</button></form></td><td>"
            f"<form method='post' action='/cart/remove'><input type='hidden' name='product' value='{p}'>"
            f"<button aria-label='Usuń z koszyka: {PRODUCTS[p][0]}'>Usuń</button></form></td></tr>"
            for p, q in cart.items.items()
        )
        discount = cart.subtotal() - cart.total()
        body = (
            (f'<p class="ok" role="status">{message}</p>' if message else "")
            + (f'<p class="error" role="alert">{error}</p>' if error else "")
            + f"<table><tr><th>Produkt</th><th>Cena</th><th>Ilość</th><th></th></tr>{rows}</table>"
            + "<form method='post' action='/cart/discount'><label>Kod rabatowy <input name='code'></label>"
            "<button>Zastosuj kod</button></form>"
            + f"<p>Wartość produktów: <strong data-testid='subtotal'>{money(cart.subtotal())}</strong></p>"
            + (f"<p>Rabat: <strong data-testid='discount'>-{money(discount)}</strong></p>" if discount else "")
            + f"<p>Do zapłaty (bez dostawy): <strong data-testid='total'>{money(cart.total())}</strong></p>"
            + '<p><a href="/checkout">Przejdź do zamówienia</a></p>'
        )
        self.send(page("Koszyk", body, user))

    def cart_update(self) -> None:
        user = self.require_user()
        if not user:
            return
        data = self.form()
        cart = CARTS.setdefault(user.email, Cart())
        try:
            quantity = int(data.get("quantity", ""))
        except ValueError:
            self.cart(error="Ilość musi być liczbą.")
            return
        if quantity < 1:
            self.cart(error="Ilość musi wynosić co najmniej 1.")
            return
        # DEFECT 2: the requirement caps a line at 10 items; the check is missing.
        if data.get("product") in cart.items:
            cart.items[data["product"]] = quantity
        self.cart(message="Zaktualizowano koszyk.")

    def cart_remove(self) -> None:
        user = self.require_user()
        if not user:
            return
        cart = CARTS.setdefault(user.email, Cart())
        cart.items.pop(self.form().get("product", ""), None)
        if not cart.items:
            cart.discounts.clear()
        self.redirect("/cart")

    def cart_discount(self) -> None:
        user = self.require_user()
        if not user:
            return
        code = self.form().get("code", "").upper()
        if code not in DISCOUNTS:
            self.cart(error="Nieprawidłowy kod rabatowy.")
            return
        CARTS.setdefault(user.email, Cart()).discounts.append(code)
        self.cart(message=f"Zastosowano kod {code}.")

    # --- checkout and orders --------------------------------------------------------------
    def checkout_form(self, errors: dict[str, str] | None = None, values: dict[str, str] | None = None) -> None:
        user = self.require_user()
        if not user:
            return
        cart = CARTS.setdefault(user.email, Cart())
        if not cart.items:
            self.redirect("/cart")
            return
        errors, values = errors or {}, values or {}

        def field_html(name: str, label: str) -> str:
            err = f'<span class="error" id="{name}-error">{errors[name]}</span>' if name in errors else ""
            value = html.escape(values.get(name, ""))
            return f'<label>{label} <input name="{name}" value="{value}" aria-describedby="{name}-error"></label>{err}'

        options = "".join(
            f'<option value="{k}"{" selected" if values.get("delivery") == k else ""}>{n} ({money(c)})</option>'
            for k, (n, c) in DELIVERY.items()
        )
        body = (
            ('<p class="error" role="alert">Popraw błędy w formularzu.</p>' if errors else "")
            + f"<p>Do zapłaty za produkty: <strong data-testid='total'>{money(cart.total())}</strong></p>"
            + '<form method="post" action="/checkout">'
            + field_html("name", "Imię i nazwisko")
            + field_html("street", "Ulica i numer")
            + field_html("postal", "Kod pocztowy")
            + field_html("city", "Miasto")
            + f'<label>Sposób dostawy <select name="delivery">{options}</select></label>'
            + '<label><input type="checkbox" name="terms" value="1"> Akceptuję regulamin</label>'
            + (f'<span class="error">{errors["terms"]}</span>' if "terms" in errors else "")
            + "<button>Zamawiam i płacę</button></form>"
        )
        self.send(page("Zamówienie", body, user), HTTPStatus.UNPROCESSABLE_ENTITY if errors else HTTPStatus.OK)

    def checkout(self) -> None:
        user = self.require_user()
        if not user:
            return
        cart = CARTS.setdefault(user.email, Cart())
        data = self.form()
        errors = {}
        for name, label in (("name", "Imię i nazwisko"), ("street", "Ulica"), ("city", "Miasto")):
            if len(data.get(name, "")) < 2:
                errors[name] = f"Pole {label} jest wymagane."
        if not POSTAL_RE.match(data.get("postal", "")):
            errors["postal"] = "Kod pocztowy musi mieć format 00-000."
        if data.get("delivery") not in DELIVERY:
            errors["delivery"] = "Wybierz sposób dostawy."
        if data.get("terms") != "1":
            errors["terms"] = "Musisz zaakceptować regulamin."
        if errors or not cart.items:
            self.checkout_form(errors, data)
            return
        goods = cart.total()
        delivery_name, cost = DELIVERY[data["delivery"]]
        if data["delivery"] == "kurier" and goods > FREE_COURIER_FROM:  # DEFECT 3: should be >=
            cost = Decimal("0")
        order = Order(
            id=len(ORDERS) + 1001,
            email=user.email,
            lines=list(cart.items.items()),
            goods=goods,
            delivery=delivery_name,
            delivery_cost=cost,
            address=f"{data['name']}, {data['street']}, {data['postal']} {data['city']}",
        )
        ORDERS.append(order)
        CARTS[user.email] = Cart()
        self.redirect(f"/orders/{order.id}")

    def order_html(self, order: Order) -> str:
        lines = "".join(f"<li>{PRODUCTS[p][0]} × {q}</li>" for p, q in order.lines)
        return (
            f"<p>Status: <strong data-testid='status'>{order.status}</strong></p><ul>{lines}</ul>"
            f"<p>Produkty: {money(order.goods)}</p><p>Dostawa ({order.delivery}): "
            f"<span data-testid='delivery-cost'>{money(order.delivery_cost)}</span></p>"
            f"<p>Razem: <strong data-testid='order-total'>{money(order.total)}</strong></p><p>Adres: {html.escape(order.address)}</p>"
        )

    def order(self, order_id: int) -> None:
        user = self.require_user()
        if not user:
            return
        order = next((o for o in ORDERS if o.id == order_id and (o.email == user.email or user.admin)), None)
        if not order:
            self.send(page("Nie znaleziono", "<p>Nie ma takiego zamówienia.</p>", user), HTTPStatus.NOT_FOUND)
            return
        self.send(page(f"Zamówienie nr {order.id}", '<p class="ok" role="status">Dziękujemy za zamówienie.</p>' + self.order_html(order), user))

    def orders(self) -> None:
        user = self.require_user()
        if not user:
            return
        mine = [o for o in ORDERS if o.email == user.email]
        rows = "".join(
            f'<tr><td><a href="/orders/{o.id}">Zamówienie nr {o.id}</a></td><td>{money(o.total)}</td><td>{o.status}</td></tr>' for o in mine
        )
        body = f"<table><tr><th>Numer</th><th>Kwota</th><th>Status</th></tr>{rows}</table>" if mine else "<p>Nie masz jeszcze zamówień.</p>"
        self.send(page("Moje zamówienia", body, user))

    # --- admin ----------------------------------------------------------------------------
    def require_admin(self) -> User | None:
        user = self.require_user()
        if user and not user.admin:
            self.send(page("Brak dostępu", "<p>Ta strona jest tylko dla administratora.</p>", user), HTTPStatus.FORBIDDEN)
            return None
        return user

    def admin_orders(self) -> None:
        user = self.require_admin()
        if not user:
            return
        rows = "".join(
            f"<tr><td>{o.id}</td><td>{o.email}</td><td>{money(o.total)}</td><td>{o.status}</td><td>"
            + (
                f"<form method='post' action='/admin/cancel'><input type='hidden' name='id' value='{o.id}'>"
                f"<button aria-label='Anuluj zamówienie {o.id}'>Anuluj</button></form>"
                if o.status == "Nowe"
                else ""
            )
            + "</td></tr>"
            for o in ORDERS
        )
        body = (
            f"<table><tr><th>Nr</th><th>Klient</th><th>Kwota</th><th>Status</th><th></th></tr>{rows}</table>"
            "<form method='post' action='/admin/purge'><button>Usuń wszystkie zamówienia</button></form>"
        )
        self.send(page("Wszystkie zamówienia", body, user))

    def admin_cancel(self) -> None:
        if not self.require_admin():
            return
        order_id = int(self.form().get("id", "0") or 0)
        for order in ORDERS:
            if order.id == order_id and order.status == "Nowe":
                order.status = "Anulowane"
        self.redirect("/admin/orders")

    def admin_purge(self) -> None:
        if not self.require_admin():
            return
        ORDERS.clear()
        self.redirect("/admin/orders")


def main() -> None:
    port = int(os.environ.get("PORT", "8080"))
    print(f"demo shop on :{port}", flush=True)
    ThreadingHTTPServer(("0.0.0.0", port), Handler).serve_forever()  # noqa: S104 - container


if __name__ == "__main__":
    main()
