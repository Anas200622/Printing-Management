import os
import random
import secrets
import smtplib
import string
import uuid
from datetime import datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal
from email.message import EmailMessage
from functools import wraps

from dotenv import load_dotenv
from flask import Flask, current_app, flash, jsonify, redirect, render_template, request, session, url_for
from flask_login import LoginManager, UserMixin, current_user, login_user, logout_user
from flask_sqlalchemy import SQLAlchemy
from flask_wtf import CSRFProtect
from sqlalchemy import ForeignKey, Numeric, String, Text, func, inspect, text
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship
from sqlalchemy.pool import NullPool
from werkzeug.security import check_password_hash, generate_password_hash
from werkzeug.utils import secure_filename

from forms import AddressForm, AdminLoginForm, ChangePasswordForm, LoginForm, OTPForm, RegisterForm, SupportForm

load_dotenv()

BASE_DIR = os.path.abspath(os.path.dirname(__file__))

# APP CONFIGURATION
app = Flask(__name__)
secret_key = os.environ.get("SECRET_KEY")
if not secret_key:
    raise RuntimeError("SECRET_KEY environment variable is not set")
app.config["SECRET_KEY"] = secret_key
app.config["SESSION_COOKIE_HTTPONLY"] = True
app.config["SESSION_COOKIE_SAMESITE"] = "Lax"
app.config["SESSION_COOKIE_SECURE"] = os.environ.get("FLASK_ENV") == "production"
app.config["UPLOAD_FOLDER"] = os.path.join(BASE_DIR, os.environ.get("UPLOAD_FOLDER", "uploads"))
app.config["ALLOWED_UPLOAD_EXTENSIONS"] = {"pdf", "doc", "docx", "jpg", "jpeg", "png"}
app.config["MAX_CONTENT_LENGTH"] = int(os.environ.get("MAX_CONTENT_LENGTH_MB", 15)) * 1024 * 1024
app.config["GEMINI_API_KEY"] = os.environ.get("GEMINI_API_KEY", "")
app.config["AI_MODEL"] = os.environ.get("AI_MODEL", "gemini-2.5-flash")
os.makedirs(app.config["UPLOAD_FOLDER"], exist_ok=True)

csrf = CSRFProtect(app)

login_manager = LoginManager()
login_manager.init_app(app)


class Base(DeclarativeBase):
    pass


database_url = os.environ.get("SUPABASE")
if not database_url:
    raise RuntimeError("SUPABASE environment variable is not set")
if database_url.startswith("postgres://"):
    database_url = database_url.replace("postgres://", "postgresql://", 1)
app.config["SQLALCHEMY_DATABASE_URI"] = database_url

if database_url.startswith("postgresql"):
    db = SQLAlchemy(model_class=Base, engine_options={"poolclass": NullPool})
else:
    db = SQLAlchemy(model_class=Base)

db.init_app(app)


def money_column(**kwargs):
    return mapped_column(Numeric(10, 2), **kwargs)


def created_column():
    return mapped_column(db.DateTime, default=datetime.utcnow)


def updated_column():
    return mapped_column(db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)


# DATABASE MODELS
class User(UserMixin, db.Model):
    """A registered customer."""

    __tablename__ = "users"
    id: Mapped[int] = mapped_column(primary_key=True)
    full_name: Mapped[str] = mapped_column(String(120))
    email: Mapped[str] = mapped_column(String(150), unique=True, index=True)
    phone: Mapped[str] = mapped_column(String(20), unique=True)
    password_hash: Mapped[str] = mapped_column(String(255))
    is_active: Mapped[bool] = mapped_column(default=True)
    created_at: Mapped[datetime] = created_column()
    updated_at: Mapped[datetime] = updated_column()

    addresses = relationship("Address", backref="user", cascade="all, delete-orphan")
    documents = relationship("UploadedDocument", backref="user", cascade="all, delete-orphan")
    cart = relationship("Cart", backref="user", uselist=False, cascade="all, delete-orphan")
    orders = relationship("Order", backref="user", cascade="all, delete-orphan")
    complaints = relationship("Complaint", backref="user", cascade="all, delete-orphan")
    notifications = relationship("Notification", backref="user", cascade="all, delete-orphan")
    chat_sessions = relationship("ChatSession", backref="user", cascade="all, delete-orphan")

    def get_id(self):
        return f"user:{self.id}"

    def set_password(self, raw_password):
        self.password_hash = generate_password_hash(raw_password)

    def check_password(self, raw_password):
        return check_password_hash(self.password_hash, raw_password)


class Admin(UserMixin, db.Model):
    """Separate table from User, so a customer can never become an admin."""

    __tablename__ = "admins"
    id: Mapped[int] = mapped_column(primary_key=True)
    username: Mapped[str] = mapped_column(String(80), unique=True)
    email: Mapped[str] = mapped_column(String(150), unique=True)
    password_hash: Mapped[str] = mapped_column(String(255))
    is_super_admin: Mapped[bool] = mapped_column(default=True)
    created_at: Mapped[datetime] = created_column()

    def get_id(self):
        return f"admin:{self.id}"

    set_password = User.set_password
    check_password = User.check_password


class Address(db.Model):
    __tablename__ = "addresses"
    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    label: Mapped[str | None] = mapped_column(String(50), default="Home")
    contact_name: Mapped[str] = mapped_column(String(120))
    contact_phone: Mapped[str] = mapped_column(String(20))
    line1: Mapped[str] = mapped_column(String(255))
    line2: Mapped[str | None] = mapped_column(String(255))
    city: Mapped[str] = mapped_column(String(100))
    state: Mapped[str] = mapped_column(String(100))
    pincode: Mapped[str] = mapped_column(String(12))
    is_default: Mapped[bool | None] = mapped_column(default=False)
    created_at: Mapped[datetime] = created_column()

    def full_text(self):
        parts = [self.line1, self.line2, self.city, self.state, self.pincode]
        return ", ".join(p for p in parts if p)


class Category(db.Model):
    """Used for both printing and stationery, told apart by `kind`."""

    __tablename__ = "categories"
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(100))
    kind: Mapped[str] = mapped_column(String(20))
    icon: Mapped[str | None] = mapped_column(String(50), default="folder")
    sort_order: Mapped[int | None] = mapped_column(default=0)
    is_active: Mapped[bool | None] = mapped_column(default=True)

    printing_services = relationship("PrintingService", backref="category")
    stationery_products = relationship("StationeryProduct", backref="category")


class PrintingService(db.Model):
    """Printing catalogue. Prices live in the database and are edited from the admin panel."""

    __tablename__ = "printing_services"
    id: Mapped[int] = mapped_column(primary_key=True)
    category_id: Mapped[int | None] = mapped_column(ForeignKey("categories.id"))
    name: Mapped[str] = mapped_column(String(120))
    slug: Mapped[str] = mapped_column(String(140), unique=True)
    description: Mapped[str | None] = mapped_column(Text)
    paper_size: Mapped[str | None] = mapped_column(String(10))
    print_type: Mapped[str | None] = mapped_column(String(10))
    price_per_page: Mapped[Decimal] = money_column(default=0)
    double_side_extra: Mapped[Decimal | None] = money_column(default=0)
    is_configurable: Mapped[bool | None] = mapped_column(default=True)
    flat_price: Mapped[Decimal | None] = money_column()
    image: Mapped[str | None] = mapped_column(String(255), default="printing/default.svg")
    is_active: Mapped[bool | None] = mapped_column(default=True)
    created_at: Mapped[datetime] = created_column()
    updated_at: Mapped[datetime] = updated_column()


class StationeryProduct(db.Model):
    __tablename__ = "stationery_products"
    id: Mapped[int] = mapped_column(primary_key=True)
    category_id: Mapped[int | None] = mapped_column(ForeignKey("categories.id"))
    name: Mapped[str] = mapped_column(String(150))
    description: Mapped[str | None] = mapped_column(Text)
    price: Mapped[Decimal] = money_column(default=0)
    stock: Mapped[int] = mapped_column(default=0)
    image: Mapped[str | None] = mapped_column(String(255), default="stationery/default.svg")
    is_active: Mapped[bool | None] = mapped_column(default=True)
    created_at: Mapped[datetime] = created_column()
    updated_at: Mapped[datetime] = updated_column()

    def in_stock(self):
        return self.stock > 0


class UploadedDocument(db.Model):
    """Metadata for an uploaded file; the bytes are stored under UPLOAD_FOLDER."""

    __tablename__ = "uploaded_documents"
    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    original_filename: Mapped[str] = mapped_column(String(255))
    stored_filename: Mapped[str] = mapped_column(String(255), unique=True)
    file_extension: Mapped[str] = mapped_column(String(10))
    file_size_bytes: Mapped[int] = mapped_column()
    page_count: Mapped[int | None] = mapped_column(default=1)
    created_at: Mapped[datetime] = created_column()

    print_configurations = relationship("PrintConfiguration", backref="document")


class PrintConfiguration(db.Model):
    __tablename__ = "print_configurations"
    id: Mapped[int] = mapped_column(primary_key=True)
    document_id: Mapped[int] = mapped_column(ForeignKey("uploaded_documents.id"))
    printing_service_id: Mapped[int] = mapped_column(ForeignKey("printing_services.id"))
    paper_size: Mapped[str] = mapped_column(String(10), default="A4")
    print_type: Mapped[str] = mapped_column(String(10), default="BW")
    print_side: Mapped[str] = mapped_column(String(10), default="SINGLE")
    copies: Mapped[int] = mapped_column(default=1)
    binding: Mapped[str | None] = mapped_column(String(20), default="NONE")
    page_count: Mapped[int] = mapped_column(default=1)
    computed_total: Mapped[Decimal] = money_column(default=0)
    created_at: Mapped[datetime] = created_column()

    printing_service = relationship("PrintingService")


class PhotoConfiguration(db.Model):
    """Configuration and server-calculated price for photo and passport photo items."""

    __tablename__ = "photo_configurations"
    id: Mapped[int] = mapped_column(primary_key=True)
    document_id: Mapped[int] = mapped_column(ForeignKey("uploaded_documents.id"))
    photo_type: Mapped[str] = mapped_column(String(20))
    photo_size: Mapped[str | None] = mapped_column(String(20))
    frame: Mapped[str | None] = mapped_column(String(20), default="NONE")
    quantity: Mapped[int] = mapped_column(default=1)
    computed_total: Mapped[Decimal] = money_column(default=0)
    created_at: Mapped[datetime] = created_column()

    document = relationship("UploadedDocument")

    def display_name(self):
        if self.photo_type == "PASSPORT":
            return "Passport Photo"
        return f"Photo - {self.photo_size or 'Photo'}"


class Cart(db.Model):
    __tablename__ = "carts"
    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), unique=True)
    created_at: Mapped[datetime] = created_column()
    updated_at: Mapped[datetime] = updated_column()

    items = relationship("CartItem", backref="cart", cascade="all, delete-orphan", order_by="CartItem.id")

    def subtotal(self):
        return sum((item.line_total() for item in self.items), 0)


class CartItem(db.Model):
    """item_type: PRINTING / STATIONERY / PHOTO / PASSPORT"""

    __tablename__ = "cart_items"
    id: Mapped[int] = mapped_column(primary_key=True)
    cart_id: Mapped[int] = mapped_column(ForeignKey("carts.id"), index=True)
    item_type: Mapped[str] = mapped_column(String(20))
    print_configuration_id: Mapped[int | None] = mapped_column(ForeignKey("print_configurations.id"))
    photo_configuration_id: Mapped[int | None] = mapped_column(ForeignKey("photo_configurations.id"))
    stationery_product_id: Mapped[int | None] = mapped_column(ForeignKey("stationery_products.id"))
    quantity: Mapped[int] = mapped_column(default=1)
    unit_price: Mapped[Decimal] = money_column(default=0)
    created_at: Mapped[datetime] = created_column()

    print_configuration = relationship("PrintConfiguration")
    photo_configuration = relationship("PhotoConfiguration")
    stationery_product = relationship("StationeryProduct")

    def display_name(self):
        if self.item_type == "PRINTING" and self.print_configuration:
            service = self.print_configuration.printing_service
            return service.name if service else "Printing item"
        if self.item_type in ("PHOTO", "PASSPORT") and self.photo_configuration:
            return self.photo_configuration.display_name()
        if self.item_type == "STATIONERY" and self.stationery_product:
            return self.stationery_product.name
        return "Item"

    def line_total(self):
        if self.item_type == "PRINTING" and self.print_configuration:
            return float(self.print_configuration.computed_total)
        if self.item_type in ("PHOTO", "PASSPORT") and self.photo_configuration:
            return float(self.photo_configuration.computed_total)
        return float(self.unit_price) * self.quantity


ORDER_STATUSES = [
    "Pending",
    "Confirmed",
    "Printing",
    "Ready for Delivery",
    "Out for Delivery",
    "Delivered",
    "Cancelled",
]


class Order(db.Model):
    __tablename__ = "orders"
    id: Mapped[int] = mapped_column(primary_key=True)
    order_number: Mapped[str] = mapped_column(String(30), unique=True, index=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    address_id: Mapped[int] = mapped_column(ForeignKey("addresses.id"))
    coupon_id: Mapped[int | None] = mapped_column(ForeignKey("coupons.id"))
    subtotal: Mapped[Decimal] = money_column(default=0)
    delivery_charge: Mapped[Decimal] = money_column(default=0)
    discount_amount: Mapped[Decimal] = money_column(default=0)
    total_amount: Mapped[Decimal] = money_column(default=0)
    payment_method: Mapped[str] = mapped_column(String(20), default="COD")
    status: Mapped[str] = mapped_column(String(30), default="Pending")
    contact_name: Mapped[str | None] = mapped_column(String(120))
    contact_phone: Mapped[str | None] = mapped_column(String(20))
    created_at: Mapped[datetime] = created_column()
    updated_at: Mapped[datetime] = updated_column()

    address = relationship("Address")
    coupon = relationship("Coupon")
    items = relationship("OrderItem", backref="order", cascade="all, delete-orphan", order_by="OrderItem.id")

    def status_index(self):
        return ORDER_STATUSES.index(self.status) if self.status in ORDER_STATUSES else 0


class OrderItem(db.Model):
    __tablename__ = "order_items"
    id: Mapped[int] = mapped_column(primary_key=True)
    order_id: Mapped[int] = mapped_column(ForeignKey("orders.id"), index=True)
    item_type: Mapped[str] = mapped_column(String(20))
    name_snapshot: Mapped[str] = mapped_column(String(200))
    details_snapshot: Mapped[str | None] = mapped_column(Text)
    quantity: Mapped[int] = mapped_column(default=1)
    unit_price: Mapped[Decimal] = money_column(default=0)
    line_total: Mapped[Decimal] = money_column(default=0)


class Coupon(db.Model):
    __tablename__ = "coupons"
    id: Mapped[int] = mapped_column(primary_key=True)
    code: Mapped[str] = mapped_column(String(40), unique=True)
    discount_type: Mapped[str] = mapped_column(String(10))
    discount_value: Mapped[Decimal] = money_column()
    minimum_order_value: Mapped[Decimal | None] = money_column(default=0)
    maximum_discount: Mapped[Decimal | None] = money_column()
    active: Mapped[bool | None] = mapped_column(default=True)
    expiry_date: Mapped[datetime | None] = mapped_column(db.DateTime)
    created_at: Mapped[datetime] = created_column()

    def is_valid_now(self):
        if not self.active:
            return False
        return not (self.expiry_date and datetime.utcnow() > self.expiry_date)


class Complaint(db.Model):
    __tablename__ = "complaints"
    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    order_id: Mapped[int | None] = mapped_column(ForeignKey("orders.id"))
    category: Mapped[str] = mapped_column(String(30))
    subject: Mapped[str] = mapped_column(String(150))
    message: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(20), default="Open")
    created_at: Mapped[datetime] = created_column()
    updated_at: Mapped[datetime] = updated_column()

    order = relationship("Order")


class Notification(db.Model):
    __tablename__ = "notifications"
    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    title: Mapped[str] = mapped_column(String(150))
    message: Mapped[str] = mapped_column(String(500))
    is_read: Mapped[bool | None] = mapped_column(default=False)
    created_at: Mapped[datetime] = created_column()


class ChatSession(db.Model):
    __tablename__ = "chat_sessions"
    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    created_at: Mapped[datetime] = created_column()
    updated_at: Mapped[datetime] = updated_column()

    messages = relationship(
        "ChatMessage", backref="session", cascade="all, delete-orphan", order_by="ChatMessage.created_at"
    )


class ChatMessage(db.Model):
    __tablename__ = "chat_messages"
    id: Mapped[int] = mapped_column(primary_key=True)
    session_id: Mapped[int] = mapped_column(ForeignKey("chat_sessions.id"), index=True)
    sender: Mapped[str] = mapped_column(String(10))
    message: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = created_column()


class Setting(db.Model):
    """Key/value store for admin-editable business settings."""

    __tablename__ = "settings"
    id: Mapped[int] = mapped_column(primary_key=True)
    key: Mapped[str] = mapped_column(String(80), unique=True)
    value: Mapped[str] = mapped_column(String(255))
    description: Mapped[str | None] = mapped_column(String(255))

    @staticmethod
    def get(key, default=None):
        row = Setting.query.filter_by(key=key).first()
        return row.value if row else default

    @staticmethod
    def get_float(key, default=0.0):
        try:
            return float(Setting.get(key, default))
        except (TypeError, ValueError):
            return default

    @staticmethod
    def set(key, value, description=None):
        row = Setting.query.filter_by(key=key).first()
        if row:
            row.value = str(value)
            if description:
                row.description = description
        else:
            row = Setting(key=key, value=str(value), description=description)
            db.session.add(row)
        return row


# STARTUP DATABASE CHECK
def ensure_database_schema():
    """Create missing tables, lock them from Supabase's public API and add the first admin."""
    with app.app_context():
        inspector = inspect(db.engine)
        if inspector.has_table("users"):
            if "full_name" not in {c["name"] for c in inspector.get_columns("users")}:
                raise RuntimeError(
                    "This database has another app's 'users' table. "
                    "Use a separate Supabase project for Printify."
                )
        db.create_all()
        if db.engine.dialect.name == "postgresql":
            for table in db.metadata.sorted_tables:
                db.session.execute(text(f'ALTER TABLE "{table.name}" ENABLE ROW LEVEL SECURITY'))
            db.session.commit()
        password = os.environ.get("INITIAL_ADMIN_PASSWORD")
        username = os.environ.get("INITIAL_ADMIN_USERNAME", "admin")
        if password and not Admin.query.filter_by(username=username).first():
            admin = Admin(username=username, email=os.environ.get("INITIAL_ADMIN_EMAIL", "admin@printcare.local"))
            admin.set_password(password)
            db.session.add(admin)
            db.session.commit()


try:
    ensure_database_schema()
except Exception as exc:
    # Keep the original error visible in deployment logs.
    print("DATABASE STARTUP ERROR:", exc)


# AUTH / REQUEST HELPERS
@login_manager.user_loader
def load_account(account_id):
    kind, _, number = account_id.partition(":")
    model = {"user": User, "admin": Admin}.get(kind)
    return db.session.get(model, int(number)) if model and number.isdigit() else None


def current_customer():
    account = current_user._get_current_object()
    return account if isinstance(account, User) else None


def current_admin():
    account = current_user._get_current_object()
    return account if isinstance(account, Admin) else None


@app.context_processor
def inject_globals():
    # Templates expect None (not an anonymous object) when nobody is logged in.
    return {"current_user": current_customer(), "current_admin": current_admin()}


def login_required(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        if not current_customer():
            if request.path.startswith("/api/"):
                return jsonify({"error": "Please log in."}), 401
            flash("Please log in to continue.", "warning")
            return redirect(url_for("login", next=request.path))
        return view(*args, **kwargs)

    return wrapped


def admin_required(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        if not current_admin():
            flash("Please log in as admin.", "warning")
            return redirect(url_for("admin_login"))
        return view(*args, **kwargs)

    return wrapped


def safe_next_url():
    """The ?next= page to return to after login, only if it is a local path."""
    target = request.args.get("next", "")
    if target.startswith("/") and not target.startswith("//") and "\\" not in target:
        return target
    return None


def flash_form_errors(form):
    for errors in form.errors.values():
        for error in errors:
            flash(error, "danger")


# PRICING
PHOTO_PRICES = {"4x6": Decimal("20.00"), "5x7": Decimal("30.00"), "6x8": Decimal("40.00")}

FRAME_PRICES = {
    "NONE": Decimal("0.00"),
    "WHITE": Decimal("80.00"),
    "BLACK": Decimal("90.00"),
    "PREMIUM": Decimal("120.00"),
}

PASSPORT_PHOTO_PRICE = Decimal("10.00")


def _money(value):
    return Decimal(str(value)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def compute_print_price(printing_service, paper_size, print_type, print_side, copies, binding, page_count):
    """Server-side calculation for one printing configuration."""

    copies = max(1, int(copies or 1))
    page_count = max(1, int(page_count or 1))

    if printing_service.is_configurable:
        price_per_page = Decimal(str(printing_service.price_per_page or 0))

        if print_side == "DOUBLE":
            price_per_page += Decimal(str(printing_service.double_side_extra or 0))

        printing_subtotal = price_per_page * page_count * copies

    else:
        printing_subtotal = Decimal(str(printing_service.flat_price or 0)) * copies

        price_per_page = Decimal(str(printing_service.flat_price or 0))

    binding_cost = Decimal("0")

    if binding == "SPIRAL":
        spiral_price = Decimal(str(Setting.get_float("spiral_binding_price", 20)))

        binding_cost = spiral_price * copies

    total = printing_subtotal + binding_cost

    return {
        "price_per_page": float(_money(price_per_page)),
        "printing_subtotal": float(_money(printing_subtotal)),
        "binding_cost": float(_money(binding_cost)),
        "total": float(_money(total)),
    }


def compute_photo_price(photo_size, frame, quantity):
    """
    Server-side price calculation for normal photo printing.

    Photo prices:
        4x6      = Rs. 20
        5x7      = Rs. 30
        6x8      = Rs. 40

    Frame prices:
        NONE     = Rs. 0
        WHITE    = Rs. 80
        BLACK    = Rs. 90
        PREMIUM  = Rs. 120

    Frame price is charged per copy.
    """

    if photo_size not in PHOTO_PRICES:
        raise ValueError("Invalid photo size.")

    frame = (frame or "NONE").upper()

    if frame not in FRAME_PRICES:
        raise ValueError("Invalid photo frame.")

    quantity = max(1, min(100, int(quantity or 1)))

    price_per_copy = PHOTO_PRICES[photo_size]
    frame_price_per_copy = FRAME_PRICES[frame]

    photo_subtotal = price_per_copy * quantity

    frame_subtotal = frame_price_per_copy * quantity

    total = photo_subtotal + frame_subtotal

    return {
        "photo_size": photo_size,
        "frame": frame,
        "quantity": quantity,
        "price_per_copy": float(_money(price_per_copy)),
        "frame_price_per_copy": float(_money(frame_price_per_copy)),
        "photo_subtotal": float(_money(photo_subtotal)),
        "frame_subtotal": float(_money(frame_subtotal)),
        "total": float(_money(total)),
    }


def compute_passport_photo_price(quantity):
    """
    Server-side price calculation for passport photos.

    Price:
        Rs. 10 per copy

    Quantity:
        1 to 12
    """

    quantity = max(1, min(12, int(quantity or 1)))

    total = PASSPORT_PHOTO_PRICE * quantity

    return {
        "quantity": quantity,
        "price_per_copy": float(_money(PASSPORT_PHOTO_PRICE)),
        "total": float(_money(total)),
    }


def compute_cart_totals(cart):
    """Calculate subtotal, delivery charge and minimum order status."""

    subtotal = Decimal("0")

    for item in cart.items:
        subtotal += Decimal(str(item.line_total()))

    min_order = Decimal(str(Setting.get_float("minimum_order_value", 100)))

    free_delivery_threshold = Decimal(str(Setting.get_float("free_delivery_threshold", 100)))

    delivery_charge_setting = Decimal(str(Setting.get_float("delivery_charge", 30)))

    if subtotal >= free_delivery_threshold:
        delivery_charge = Decimal("0")
    else:
        delivery_charge = delivery_charge_setting

    return {
        "subtotal": float(_money(subtotal)),
        "delivery_charge": float(_money(delivery_charge)),
        "minimum_order_value": float(_money(min_order)),
        "meets_minimum_order": (subtotal >= min_order),
        "free_delivery_threshold": float(_money(free_delivery_threshold)),
    }


def validate_coupon(coupon, subtotal):
    """Validate and calculate coupon discount."""

    subtotal = Decimal(str(subtotal))

    if coupon is None:
        return (False, Decimal("0"), "Invalid coupon code.")

    if not coupon.is_valid_now():
        return (False, Decimal("0"), "This coupon is inactive or has expired.")

    if subtotal < Decimal(str(coupon.minimum_order_value or 0)):
        return (
            False,
            Decimal("0"),
            (f"Minimum order of Rs. " f"{coupon.minimum_order_value} " f"required for this coupon."),
        )

    if coupon.discount_type == "PERCENT":
        discount = subtotal * Decimal(str(coupon.discount_value)) / Decimal("100")

        if coupon.maximum_discount is not None:
            discount = min(discount, Decimal(str(coupon.maximum_discount)))

    else:
        # FIXED
        discount = Decimal(str(coupon.discount_value))

    discount = min(discount, subtotal)

    return (True, _money(discount), "Coupon applied successfully.")


def compute_order_summary(cart, coupon=None):
    """Full checkout-time summary."""

    totals = compute_cart_totals(cart)

    subtotal = Decimal(str(totals["subtotal"]))

    delivery_charge = Decimal(str(totals["delivery_charge"]))

    discount = Decimal("0")
    coupon_message = None

    if coupon is not None:
        valid, discount, coupon_message = validate_coupon(coupon, subtotal)

        if not valid:
            discount = Decimal("0")

    total = subtotal + delivery_charge - discount

    if total < 0:
        total = Decimal("0")

    return {
        "subtotal": float(_money(subtotal)),
        "delivery_charge": float(_money(delivery_charge)),
        "discount_amount": float(_money(discount)),
        "total_amount": float(_money(total)),
        "coupon_message": coupon_message,
    }


# CART
def get_or_create_cart(user):
    """Return the user's existing cart or create one."""
    if user.cart:
        return user.cart

    cart = Cart(user_id=user.id)
    db.session.add(cart)
    db.session.commit()
    return cart


def add_printing_item_to_cart(
    user, document, printing_service, paper_size, print_type, print_side, copies, binding, page_count
):
    """Create a printing configuration and add it to the cart."""

    cart = get_or_create_cart(user)

    breakdown = compute_print_price(
        printing_service, paper_size, print_type, print_side, copies, binding, page_count
    )

    config = PrintConfiguration(
        document_id=document.id,
        printing_service_id=printing_service.id,
        paper_size=paper_size,
        print_type=print_type,
        print_side=print_side,
        copies=copies,
        binding=binding,
        page_count=page_count,
        computed_total=breakdown["total"],
    )

    db.session.add(config)
    db.session.flush()

    item = CartItem(
        cart_id=cart.id,
        item_type="PRINTING",
        print_configuration_id=config.id,
        quantity=1,
        unit_price=breakdown["total"],
    )

    db.session.add(item)
    db.session.commit()

    return item


def add_photo_item_to_cart(user, document, photo_size, frame, quantity, computed_total):
    """
    Create a normal PHOTO configuration and add it to the cart.

    The price is calculated before this function is called.
    The calculated result is stored in PhotoConfiguration.
    """

    cart = get_or_create_cart(user)

    quantity = max(1, min(100, int(quantity)))

    config = PhotoConfiguration(
        document_id=document.id,
        photo_type="PHOTO",
        photo_size=photo_size,
        frame=frame,
        quantity=quantity,
        computed_total=computed_total,
    )

    db.session.add(config)
    db.session.flush()

    item = CartItem(
        cart_id=cart.id, item_type="PHOTO", photo_configuration_id=config.id, quantity=1, unit_price=computed_total
    )

    db.session.add(item)
    db.session.commit()

    return item


def add_passport_photo_item_to_cart(user, document, quantity, computed_total):
    """
    Create a PASSPORT photo configuration and add it to the cart.
    """

    cart = get_or_create_cart(user)

    quantity = max(1, min(12, int(quantity)))

    config = PhotoConfiguration(
        document_id=document.id,
        photo_type="PASSPORT",
        photo_size=None,
        frame=None,
        quantity=quantity,
        computed_total=computed_total,
    )

    db.session.add(config)
    db.session.flush()

    item = CartItem(
        cart_id=cart.id,
        item_type="PASSPORT",
        photo_configuration_id=config.id,
        quantity=1,
        unit_price=computed_total,
    )

    db.session.add(item)
    db.session.commit()

    return item


def add_stationery_item_to_cart(user, product: StationeryProduct, quantity=1):
    """Add a stationery product or increase its existing quantity."""

    cart = get_or_create_cart(user)

    quantity = max(1, int(quantity))

    existing = CartItem.query.filter_by(
        cart_id=cart.id, item_type="STATIONERY", stationery_product_id=product.id
    ).first()

    if existing:
        existing.quantity += quantity
        db.session.commit()
        return existing

    item = CartItem(
        cart_id=cart.id,
        item_type="STATIONERY",
        stationery_product_id=product.id,
        quantity=quantity,
        unit_price=product.price,
    )

    db.session.add(item)
    db.session.commit()

    return item


def update_cart_item_quantity(user, item_id, quantity):
    """Update stationery quantity or remove an item."""

    item = CartItem.query.join(Cart).filter(CartItem.id == item_id, Cart.user_id == user.id).first()

    if not item:
        return None

    quantity = int(quantity)

    if quantity <= 0:
        db.session.delete(item)
        db.session.commit()
        return None

    if item.item_type == "STATIONERY":
        item.quantity = quantity

    db.session.commit()

    return item


def remove_cart_item(user, item_id):
    """Remove one cart item belonging to the current user."""

    item = CartItem.query.join(Cart).filter(CartItem.id == item_id, Cart.user_id == user.id).first()

    if item:
        db.session.delete(item)
        db.session.commit()
        return True

    return False


def clear_cart(user):
    """Remove all items from the user's cart."""

    cart = get_or_create_cart(user)

    for item in list(cart.items):
        db.session.delete(item)

    db.session.commit()


# ORDERS
def generate_order_number():
    """
    Professional order number:
    PM<year><5 random digits>

    Retries on the rare collision instead of trusting a raw DB integer ID.
    """

    year = datetime.utcnow().year

    for _ in range(10):
        suffix = "".join(random.choices(string.digits, k=5))

        candidate = f"PM{year}{suffix}"

        if not Order.query.filter_by(order_number=candidate).first():
            return candidate

    # Extremely unlikely fallback
    return f"PM{year}{int(datetime.utcnow().timestamp())}"


def create_order_from_cart(user, cart, address, coupon, payment_method):
    """
    Validates the cart, snapshots every item, creates the Order
    and OrderItems, decrements stationery stock, clears the cart,
    and returns the new Order.

    Raises ValueError when a business rule is violated.
    """

    if not cart.items:
        raise ValueError("Your cart is empty.")

    # Calculate final order totals
    summary = compute_order_summary(cart, coupon)

    totals = summary

    cart_totals = compute_cart_totals(cart)

    if not cart_totals["meets_minimum_order"]:
        raise ValueError(f"Minimum order value is " f"Rs. {cart_totals['minimum_order_value']:.2f}.")

    # ---------------------------------------------------------
    # Validate stationery stock before committing anything
    # ---------------------------------------------------------

    for item in cart.items:

        if item.item_type == "STATIONERY":

            product = item.stationery_product

            if not product or product.stock < item.quantity:

                raise ValueError(f"'{item.display_name()}' does not have enough stock.")

    # ---------------------------------------------------------
    # Create order
    # ---------------------------------------------------------

    order = Order(
        order_number=generate_order_number(),
        user_id=user.id,
        address_id=address.id,
        coupon_id=coupon.id if coupon else None,
        subtotal=totals["subtotal"],
        delivery_charge=totals["delivery_charge"],
        discount_amount=totals["discount_amount"],
        total_amount=totals["total_amount"],
        payment_method=payment_method,
        status="Pending",
        contact_name=address.contact_name,
        contact_phone=address.contact_phone,
    )

    db.session.add(order)

    db.session.flush()

    # ---------------------------------------------------------
    # Convert every cart item into an order item
    # ---------------------------------------------------------

    for item in cart.items:

        # =====================================================
        # PRINTING
        # =====================================================

        if item.item_type == "PRINTING":

            cfg = item.print_configuration

            svc = cfg.printing_service if cfg else None

            details = (
                f"{svc.name if svc else 'Printing'} | "
                f"{cfg.paper_size} | "
                f"{cfg.print_type} | "
                f"{cfg.print_side} side | "
                f"{cfg.copies} copies | "
                f"Binding: {cfg.binding} | "
                f"{cfg.page_count} pages/copy"
            )

            order_item = OrderItem(
                order_id=order.id,
                item_type="PRINTING",
                name_snapshot=(svc.name if svc else "Printing item"),
                details_snapshot=details,
                quantity=1,
                unit_price=item.line_total(),
                line_total=item.line_total(),
            )

        # =====================================================
        # NORMAL PHOTO
        # =====================================================

        elif item.item_type == "PHOTO":

            cfg = item.photo_configuration

            if not cfg:

                raise ValueError("Photo configuration is missing.")

            details = f"Size: {cfg.photo_size} | " f"Frame: {cfg.frame or 'NONE'} | " f"Copies: {cfg.quantity}"

            order_item = OrderItem(
                order_id=order.id,
                item_type="PHOTO",
                name_snapshot="Photo Printing",
                details_snapshot=details,
                quantity=1,
                unit_price=item.line_total(),
                line_total=item.line_total(),
            )

        # =====================================================
        # PASSPORT PHOTO
        # =====================================================

        elif item.item_type == "PASSPORT":

            cfg = item.photo_configuration

            if not cfg:

                raise ValueError("Passport photo configuration is missing.")

            details = f"Quantity: {cfg.quantity}"

            order_item = OrderItem(
                order_id=order.id,
                item_type="PASSPORT",
                name_snapshot="Passport Photo",
                details_snapshot=details,
                quantity=1,
                unit_price=item.line_total(),
                line_total=item.line_total(),
            )

        # =====================================================
        # STATIONERY
        # =====================================================

        elif item.item_type == "STATIONERY":

            product = item.stationery_product

            order_item = OrderItem(
                order_id=order.id,
                item_type="STATIONERY",
                name_snapshot=(product.name if product else "Stationery item"),
                details_snapshot=None,
                quantity=item.quantity,
                unit_price=float(item.unit_price),
                line_total=item.line_total(),
            )

            # Reduce stationery stock
            if product:

                product.stock = max(0, product.stock - item.quantity)

        # =====================================================
        # UNKNOWN ITEM TYPE
        # =====================================================

        else:

            raise ValueError(f"Unsupported cart item type: " f"{item.item_type}")

        db.session.add(order_item)

    # ---------------------------------------------------------
    # Notification
    # ---------------------------------------------------------

    notification = Notification(
        user_id=user.id,
        title="Order placed",
        message=(f"Your order {order.order_number} " f"has been placed successfully."),
    )

    db.session.add(notification)

    # ---------------------------------------------------------
    # Save everything
    # ---------------------------------------------------------

    db.session.commit()

    # Clear cart after successful order
    clear_cart(user)

    return order


def update_order_status(order: Order, new_status: str):
    """Update an order status and create a notification."""

    if new_status not in ORDER_STATUSES:

        raise ValueError("Invalid order status.")

    order.status = new_status

    db.session.add(
        Notification(
            user_id=order.user_id,
            title="Order status updated",
            message=(f"Order {order.order_number} " f"is now: {new_status}."),
        )
    )

    db.session.commit()

    return order


def tracking_timeline(order: Order):
    """
    Returns an ordered list of:
    {label, done, current}
    for the tracking UI.
    """

    if order.status == "Cancelled":

        return [
            {"label": "Order Placed", "done": True, "current": False},
            {"label": "Cancelled", "done": True, "current": True},
        ]

    steps = ORDER_STATUSES[:-1]

    current_index = steps.index(order.status) if order.status in steps else 0

    timeline = []

    for i, step in enumerate(steps):

        label = "Order Placed" if step == "Pending" else step

        timeline.append({"label": label, "done": i <= current_index, "current": i == current_index})

    return timeline


# CHATBOT
SYSTEM_PROMPT_TEMPLATE = """You are PrintCare AI, the friendly customer-care assistant for an \
online printing and stationery delivery service. Answer briefly and helpfully. \
Only use the store information given below; if something isn't covered, tell the \
customer to contact support. Never invent prices - use only the numbers given. \
Never discuss or guess any other customer's orders or personal data.

Store information:
{context}
"""


def _printing_price_lines():
    services = PrintingService.query.filter_by(is_active=True).order_by(PrintingService.id).all()
    lines = []
    for s in services:
        if s.is_configurable:
            lines.append(
                f"- {s.name}: Rs. {s.price_per_page}/page"
                + (f" (+Rs. {s.double_side_extra}/page for double-sided)" if s.double_side_extra else "")
            )
        else:
            lines.append(f"- {s.name}: Rs. {s.flat_price}")
    return lines


def _settings_lines():
    min_order = Setting.get("minimum_order_value", "100")
    free_delivery = Setting.get("free_delivery_threshold", "100")
    delivery_charge = Setting.get("delivery_charge", "30")
    support_phone = Setting.get("support_phone", "N/A")
    support_email = Setting.get("support_email", "N/A")
    return [
        f"- Minimum order value: Rs. {min_order}",
        f"- Free delivery on orders of Rs. {free_delivery} or more, else delivery charge is Rs. {delivery_charge}",
        f"- Support phone: {support_phone}, Support email: {support_email}",
    ]


def _users_own_latest_order_line(user):
    """Only ever looks up the CURRENTLY AUTHENTICATED user's own order.
    Never accepts an order number/user id from the message itself, so
    the chatbot cannot be tricked into revealing someone else's data."""
    if not user:
        return (
            "- The visitor is not logged in, so no order information is available. "
            "Ask them to log in to check order status."
        )
    order = Order.query.filter_by(user_id=user.id).order_by(Order.created_at.desc()).first()
    if not order:
        return f"- {user.full_name} has no orders yet."
    return (
        f"- {user.full_name}'s most recent order is {order.order_number}, "
        f"status: '{order.status}', total Rs. {order.total_amount}."
    )


def build_context(user):
    lines = ["Current printing prices (from database):"]
    lines += _printing_price_lines()
    lines.append("")
    lines.append("Current store settings:")
    lines += _settings_lines()
    lines.append("")
    lines.append("Authenticated customer's own order info (do not reveal any other customer's data):")
    lines.append(_users_own_latest_order_line(user))
    return "\n".join(lines)


def _call_ai_provider(user_message, context):
    api_key = current_app.config.get("GEMINI_API_KEY")

    if not api_key:
        return None

    model = current_app.config.get("AI_MODEL", "gemini-3.6-flash")
    system_prompt = SYSTEM_PROMPT_TEMPLATE.format(context=context)

    try:
        from google import genai

        client = genai.Client(api_key=api_key)

        prompt = f"""
{system_prompt}

Customer message:
{user_message}

Answer the customer briefly and helpfully.
"""

        response = client.models.generate_content(model=model, contents=prompt)

        text = (response.text or "").strip()
        return text or None

    except Exception:
        current_app.logger.exception("Gemini API call failed, using fallback FAQ.")
        return None


def _fallback_answer(user_message, user):
    msg = user_message.lower()

    def price_reply():
        lines = _printing_price_lines()
        return "Here are our current printing prices:\n" + "\n".join(lines)

    if any(k in msg for k in ["price", "cost", "how much", "rate"]):
        return price_reply()

    if "upload" in msg and "document" in msg or ("upload" in msg and "how" in msg):
        return (
            "To upload a document: go to Printing Services, choose a service, "
            "then use 'Upload Document' to pick your PDF/DOC/DOCX/JPG/PNG file. "
            "You can then configure paper size, color, sides, copies and binding."
        )

    if "where is my order" in msg or ("order" in msg and "track" in msg) or "order status" in msg:
        return _users_own_latest_order_line(user).lstrip("- ")

    if "delivery" in msg or "shipping" in msg:
        lines = _settings_lines()
        return "Delivery info:\n" + "\n".join(
            l for l in lines if "delivery" in l.lower() or "minimum" in l.lower()
        )

    if "minimum order" in msg or "min order" in msg:
        min_order = Setting.get("minimum_order_value", "100")
        return f"Our minimum order value is Rs. {min_order}."

    if "stationery" in msg:
        return (
            "We stock Pens & Pencils, Notebooks, Files & Folders and Office Supplies. "
            "Browse them under the Stationery tab."
        )

    if "cancel" in msg and "order" in msg:
        return (
            "You can request cancellation from 'My Orders' > order details if it hasn't "
            "been dispatched yet, or contact support and we'll help right away."
        )

    if "coupon" in msg or "discount" in msg or "promo" in msg:
        return (
            "You can apply a coupon code at checkout in the 'Apply Coupon' box. "
            "We'll validate it and show the discount before you pay."
        )

    if any(k in msg for k in ["complaint", "support", "help", "problem", "issue"]):
        return (
            "I'm sorry you're running into trouble. You can raise a complaint from the "
            "Support page and our team will get back to you, or reply here with more details."
        )

    return (
        "I can help with printing prices, document upload, stationery, cart, coupons, "
        "delivery, order tracking, cancellations and complaints. Could you tell me a bit "
        "more about what you need?"
    )


def get_quick_suggestions():
    return [
        "How much is A4 B&W printing?",
        "How do I upload a document?",
        "Where is my order?",
        "How much is delivery?",
        "What stationery do you have?",
        "How can I cancel my order?",
    ]


def handle_chat_message(user, session_id, user_message):
    user_message = (user_message or "").strip()
    if not user_message:
        raise ValueError("Message cannot be empty.")
    if len(user_message) > 1000:
        user_message = user_message[:1000]

    chat_session = ChatSession.query.get(session_id) if session_id else None
    if not chat_session:
        chat_session = ChatSession(user_id=user.id if user else None)
        db.session.add(chat_session)
        db.session.commit()

    db.session.add(ChatMessage(session_id=chat_session.id, sender="user", message=user_message))
    db.session.commit()

    context = build_context(user)
    ai_reply = _call_ai_provider(user_message, context)
    used_fallback = ai_reply is None
    reply_text = ai_reply if ai_reply else _fallback_answer(user_message, user)

    db.session.add(ChatMessage(session_id=chat_session.id, sender="ai", message=reply_text))
    db.session.commit()

    return {"session_id": chat_session.id, "reply": reply_text, "used_fallback": used_fallback}


# MAIN
@app.route("/")
def onboarding():
    if current_customer():
        return render_template("home.html", **home_context())
    if session.get("seen_onboarding"):
        return render_template("home.html", **home_context())
    return render_template("onboarding.html")


@app.route("/home")
def home():
    session["seen_onboarding"] = True
    return render_template("home.html", **home_context())


def home_context():
    printing_categories = (
        Category.query.filter_by(kind="printing", is_active=True).order_by(Category.sort_order).all()
    )

    stationery_categories = (
        Category.query.filter_by(kind="stationery", is_active=True).order_by(Category.sort_order).all()
    )

    popular_printing = PrintingService.query.filter_by(is_active=True).order_by(PrintingService.id).limit(7).all()

    popular_stationery = (
        StationeryProduct.query.filter_by(is_active=True).order_by(StationeryProduct.id).limit(8).all()
    )

    return {
        "printing_categories": printing_categories,
        "stationery_categories": stationery_categories,
        "popular_printing": popular_printing,
        "popular_stationery": popular_stationery,
    }


@app.route("/categories")
def categories():
    printing_categories = (
        Category.query.filter_by(kind="printing", is_active=True).order_by(Category.sort_order).all()
    )
    stationery_categories = (
        Category.query.filter_by(kind="stationery", is_active=True).order_by(Category.sort_order).all()
    )
    return render_template(
        "categories.html", printing_categories=printing_categories, stationery_categories=stationery_categories
    )


@app.route("/search")
def search():
    q = request.args.get("q", "").strip()
    services, products = [], []
    if q:
        like = f"%{q}%"
        services = PrintingService.query.filter(
            PrintingService.is_active == True, PrintingService.name.ilike(like)
        ).all()
        products = StationeryProduct.query.filter(
            StationeryProduct.is_active == True, StationeryProduct.name.ilike(like)
        ).all()
    return render_template(
        "categories.html",
        search_query=q,
        search_services=services,
        search_products=products,
        printing_categories=[],
        stationery_categories=[],
    )


# AUTH
OTP_EXPIRY_MINUTES = 5


def send_otp_email(email, otp):
    """
    Sends the OTP to the user's email.

    SMTP settings are taken from environment variables.
    """

    smtp_server = os.environ.get("MAIL_SERVER", "smtp.gmail.com")
    smtp_port = int(os.environ.get("MAIL_PORT", "587"))
    smtp_username = os.environ.get("MAIL_USERNAME", "")
    smtp_password = os.environ.get("MAIL_PASSWORD", "")
    mail_from = os.environ.get("MAIL_FROM", smtp_username)

    if not smtp_username or not smtp_password:
        print("MAIL_USERNAME or MAIL_PASSWORD is not configured.")
        return False

    message = EmailMessage()

    message["Subject"] = "Your Printify AI Verification Code"
    message["From"] = mail_from
    message["To"] = email

    message.set_content(f"""
Hello,

Welcome to  AI!

Your account verification OTP is:

{otp}

This OTP is valid for {OTP_EXPIRY_MINUTES} minutes.

If you did not request this code, you can safely ignore this email.

Regards,
Printify AI
Printing made smarter
""")

    try:
        with smtplib.SMTP(smtp_server, smtp_port) as server:
            server.starttls()
            server.login(smtp_username, smtp_password)
            server.send_message(message)

        return True

    except Exception as e:
        print("OTP email error:", e)
        return False


def send_new_otp(pending):
    """Put a fresh hashed OTP into the pending registration and e-mail it."""
    otp = str(secrets.randbelow(900000) + 100000)
    pending["otp_hash"] = generate_password_hash(otp)
    pending["otp_expires"] = (datetime.utcnow() + timedelta(minutes=OTP_EXPIRY_MINUTES)).isoformat()
    session["pending_registration"] = pending
    return send_otp_email(pending["email"], otp)


@app.route("/register", methods=["GET", "POST"])
def register():
    if current_customer():
        return redirect(url_for("home"))
    form = RegisterForm()
    if request.method == "POST":
        valid = form.validate()
        flash_form_errors(form)
        if User.query.filter_by(email=form.email.data).first():
            flash("An account with this email already exists.", "danger")
            valid = False
        if User.query.filter_by(phone=form.phone.data).first():
            flash("An account with this phone number already exists.", "danger")
            valid = False
        if valid:
            # The password is hashed before it goes into the session.
            pending = {
                "full_name": form.full_name.data,
                "email": form.email.data,
                "phone": form.phone.data,
                "password_hash": generate_password_hash(form.password.data),
            }
            if send_new_otp(pending):
                flash("Verification code sent to your email.", "success")
                return redirect(url_for("verify_otp"))
            session.pop("pending_registration", None)
            flash("We could not send the verification code. Please check the email configuration.", "danger")
        return render_template("register.html", form=request.form)
    return render_template("register.html", form={})


@app.route("/verify-otp", methods=["GET", "POST"])
def verify_otp():
    if current_customer():
        return redirect(url_for("home"))
    pending = session.get("pending_registration")
    if not pending:
        flash("Your registration session has expired. Please register again.", "danger")
        return redirect(url_for("register"))
    form = OTPForm()
    if request.method == "POST":
        if not form.validate():
            flash_form_errors(form)
        elif datetime.utcnow() > datetime.fromisoformat(pending["otp_expires"]):
            session.pop("pending_registration", None)
            flash("The OTP has expired. Please register again.", "danger")
            return redirect(url_for("register"))
        elif not check_password_hash(pending["otp_hash"], form.otp.data):
            flash("Incorrect verification code.", "danger")
        else:
            session.pop("pending_registration", None)
            if User.query.filter((User.email == pending["email"]) | (User.phone == pending["phone"])).first():
                flash("An account with this email or phone number already exists.", "danger")
                return redirect(url_for("login"))
            db.session.add(
                User(
                    full_name=pending["full_name"],
                    email=pending["email"],
                    phone=pending["phone"],
                    password_hash=pending["password_hash"],
                )
            )
            db.session.commit()
            flash("Your account has been created successfully. You can now log in.", "success")
            return redirect(url_for("login"))
    return render_template("verify_otp.html", email=pending["email"])


@app.route("/resend-otp", methods=["POST"])
def resend_otp():
    if current_customer():
        return redirect(url_for("home"))
    pending = session.get("pending_registration")
    if not pending:
        flash("Your registration session has expired. Please register again.", "danger")
        return redirect(url_for("register"))
    if send_new_otp(pending):
        flash("A new verification code has been sent.", "success")
    else:
        flash("Could not resend the OTP. Please try again.", "danger")
    return redirect(url_for("verify_otp"))


@app.route("/login", methods=["GET", "POST"])
def login():
    if current_customer():
        return redirect(url_for("home"))
    form = LoginForm()
    if request.method == "POST":
        user = None
        if form.validate():
            user = User.query.filter(
                (User.email == form.identifier.data) | (User.phone == form.identifier.data)
            ).first()
        if not user or not user.check_password(form.password.data):
            flash("Invalid credentials. Please try again.", "danger")
        elif not user.is_active:
            flash("This account has been disabled. Contact support.", "danger")
        else:
            session.clear()
            login_user(user)
            flash(f"Welcome back, {user.full_name.split(' ')[0]}!", "success")
            return redirect(safe_next_url() or url_for("home"))
    return render_template("login.html")


@app.route("/logout", methods=["POST"])
def logout():
    if current_customer():
        logout_user()
    flash("You have been logged out.", "info")
    return redirect(url_for("login"))


# PROFILE
@app.route("/profile")
@login_required
def profile():
    return render_template("profile.html", user=current_customer())


@app.route("/profile/edit", methods=["POST"])
@login_required
def edit_profile():
    user = current_customer()
    user.full_name = request.form.get("full_name", user.full_name).strip()
    db.session.commit()
    flash("Profile updated.", "success")
    return redirect(url_for("profile"))


@app.route("/addresses")
@login_required
def addresses():
    user = current_customer()
    address_list = Address.query.filter_by(user_id=user.id).order_by(Address.is_default.desc()).all()
    return render_template("addresses.html", addresses=address_list)


@app.route("/addresses/<int:address_id>/delete", methods=["POST"])
@login_required
def delete_address(address_id):
    user = current_customer()
    address = Address.query.filter_by(id=address_id, user_id=user.id).first_or_404()
    db.session.delete(address)
    db.session.commit()
    flash("Address removed.", "info")
    return redirect(url_for("addresses"))


@app.route("/notifications")
@login_required
def notifications():
    user = current_customer()
    items = Notification.query.filter_by(user_id=user.id).order_by(Notification.created_at.desc()).all()
    Notification.query.filter_by(user_id=user.id, is_read=False).update({"is_read": True})
    db.session.commit()
    return render_template("notifications.html", notifications=items)


@app.route("/profile/change-password", methods=["POST"])
@login_required
def change_password():
    user = current_customer()
    form = ChangePasswordForm()
    valid = form.validate()
    if not user.check_password(form.current_password.data or ""):
        flash("Current password is incorrect.", "danger")
    elif not valid:
        flash_form_errors(form)
    else:
        user.set_password(form.new_password.data)
        db.session.commit()
        flash("Password changed successfully.", "success")
    return redirect(url_for("profile"))


@app.route("/addresses/add", methods=["POST"])
@login_required
def add_address():
    user = current_customer()
    form = AddressForm()
    if not form.validate_on_submit():
        flash("Please fill in all the required address fields.", "danger")
    else:
        if form.is_default.data:
            Address.query.filter_by(user_id=user.id).update({"is_default": False})
        address = Address(user_id=user.id)
        form.populate_obj(address)
        db.session.add(address)
        db.session.commit()
        flash("Address added.", "success")
    return redirect(request.referrer or url_for("addresses"))


# PRINTING
@app.route("/printing/")
def list_services():

    category_id = request.args.get("category", type=int)

    query = PrintingService.query.filter_by(is_active=True)

    if category_id:
        query = query.filter_by(category_id=category_id)

    services = query.order_by(PrintingService.id).all()

    categories = Category.query.filter_by(kind="printing", is_active=True).order_by(Category.sort_order).all()

    return render_template("printing.html", services=services, categories=categories, active_category=category_id)


@app.route("/printing/<slug>")
def printing_details(slug):

    service = PrintingService.query.filter_by(slug=slug, is_active=True).first_or_404()

    return render_template("printing_details.html", service=service)


@app.route("/printing/api/quote", methods=["POST"])
@login_required
def printing_quote():
    """
    Server-side live price preview.

    The browser sends only printing choices.
    The server finds the correct active printing
    service from paper size + print type and
    calculates the price.
    """

    data = request.get_json(force=True) or {}

    # -----------------------------------------------------
    # Read user choices
    # -----------------------------------------------------

    paper_size = (data.get("paper_size", "A4") or "A4").upper()

    print_type = (data.get("print_type", "BW") or "BW").upper()

    print_side = (data.get("print_side", "SINGLE") or "SINGLE").upper()

    binding = (data.get("binding", "NONE") or "NONE").upper()

    try:
        copies = int(data.get("copies", 1) or 1)
    except (TypeError, ValueError):
        copies = 1

    try:
        page_count = int(data.get("page_count", 1) or 1)
    except (TypeError, ValueError):
        page_count = 1

    copies = max(1, copies)

    page_count = max(1, page_count)

    # -----------------------------------------------------
    # Validate choices
    # -----------------------------------------------------

    if paper_size not in {"A4", "A3"}:
        return jsonify({"error": "Invalid paper size."}), 400

    if print_type not in {"BW", "COLOR"}:
        return jsonify({"error": "Invalid print type."}), 400

    if print_side not in {"SINGLE", "DOUBLE"}:
        return jsonify({"error": "Invalid print side."}), 400

    if binding not in {"NONE", "SPIRAL"}:
        return jsonify({"error": "Invalid binding option."}), 400

    # -----------------------------------------------------
    # Find the correct service dynamically.
    #
    # Example:
    # A4 + BW
    # A4 + COLOR
    # A3 + BW
    # A3 + COLOR
    # -----------------------------------------------------

    service = PrintingService.query.filter_by(paper_size=paper_size, print_type=print_type, is_active=True).first()

    if not service:

        return (
            jsonify(
                {
                    "error": (
                        f"No printing service is available for "
                        f"{paper_size} "
                        f"{'Color' if print_type == 'COLOR' else 'B&W'}."
                    )
                }
            ),
            404,
        )

    # -----------------------------------------------------
    # Calculate price on server.
    # -----------------------------------------------------

    breakdown = compute_print_price(service, paper_size, print_type, print_side, copies, binding, page_count)

    # Include the actual service ID for debugging/use
    # by the frontend, although the frontend does not
    # control the price.
    breakdown["printing_service_id"] = service.id

    return jsonify(breakdown)


# UPLOAD
PRINT_DOCUMENT_SESSION_KEY = "print_document_ids"


def _allowed_file(filename):
    ext = filename.rsplit(".", 1)[-1].lower() if "." in filename else ""
    return ext in current_app.config["ALLOWED_UPLOAD_EXTENSIONS"], ext


def _get_print_documents(user, fallback_document_id=None):
    """
    Get the documents belonging to the current print session.

    The normal flow uses document IDs stored in the session.
    A fallback document ID keeps the old single-document flow working.
    """
    document_ids = session.get(PRINT_DOCUMENT_SESSION_KEY, [])

    if not document_ids and fallback_document_id:
        document_ids = [fallback_document_id]

    if not document_ids:
        return []

    documents = (
        UploadedDocument.query.filter(UploadedDocument.user_id == user.id, UploadedDocument.id.in_(document_ids))
        .order_by(UploadedDocument.id.asc())
        .all()
    )

    return documents


@app.route("/upload", methods=["GET", "POST"])
@login_required
def upload_document():

    user = current_customer()

    if request.method == "POST":

        # New multiple-file upload field.
        files = request.files.getlist("documents")

        # Backward compatibility with the old single-file field.
        if not files:
            old_file = request.files.get("document")
            if old_file:
                files = [old_file]

        files = [file for file in files if file and file.filename and file.filename.strip()]

        if not files:
            flash("Please choose at least one file to upload.", "danger")
            return render_template("upload.html")

        # -------------------------------------------------
        # Validate every file BEFORE saving anything.
        # -------------------------------------------------

        prepared_files = []

        for file in files:

            original_name = secure_filename(file.filename)

            if not original_name:
                flash("One of the selected files has an invalid filename.", "danger")
                return render_template("upload.html")

            ok, ext = _allowed_file(original_name)

            if not ok:
                flash(f"Unsupported file: {original_name}. " "Allowed: PDF, DOC, DOCX, JPG, JPEG, PNG.", "danger")
                return render_template("upload.html")

            prepared_files.append({"file": file, "original_name": original_name, "extension": ext})

        upload_folder = current_app.config["UPLOAD_FOLDER"]
        os.makedirs(upload_folder, exist_ok=True)

        created_documents = []
        saved_paths = []

        try:

            # -------------------------------------------------
            # Save every uploaded file.
            # -------------------------------------------------

            for item in prepared_files:

                file = item["file"]
                original_name = item["original_name"]
                ext = item["extension"]

                stored_name = f"{uuid.uuid4().hex}.{ext}"

                dest_path = os.path.join(upload_folder, stored_name)

                file.save(dest_path)
                saved_paths.append(dest_path)

                file_size = os.path.getsize(dest_path)

                document = UploadedDocument(
                    user_id=user.id,
                    original_filename=original_name,
                    stored_filename=stored_name,
                    file_extension=ext,
                    file_size_bytes=file_size,
                    # Page count can be adjusted on the
                    # configuration screen.
                    page_count=1,
                )

                db.session.add(document)
                created_documents.append(document)

            db.session.commit()

        except Exception:
            db.session.rollback()

            # Remove files if the database operation fails.
            for path in saved_paths:
                try:
                    if os.path.exists(path):
                        os.remove(path)
                except OSError:
                    pass

            current_app.logger.exception("Failed to save uploaded print files.")

            flash("Something went wrong while uploading your files. " "Please try again.", "danger")

            return render_template("upload.html")

        # -------------------------------------------------
        # Store all document IDs for the configuration step.
        # -------------------------------------------------

        document_ids = [document.id for document in created_documents]

        session[PRINT_DOCUMENT_SESSION_KEY] = document_ids

        flash(
            f"{len(created_documents)} file"
            f"{'' if len(created_documents) == 1 else 's'} "
            "uploaded successfully. Configure your print.",
            "success",
        )

        # Use the first document ID in the URL.
        # The configuration route will load all documents
        # from the session.
        return redirect(url_for("configure_print", document_id=document_ids[0]))

    return render_template("upload.html")


@app.route("/configure/<int:document_id>", methods=["GET", "POST"])
@login_required
def configure_print(document_id):

    user = current_customer()

    documents = _get_print_documents(user, fallback_document_id=document_id)

    if not documents:
        flash("Your uploaded files could not be found.", "danger")

        session.pop(PRINT_DOCUMENT_SESSION_KEY, None)

        return redirect(url_for("upload_document"))

    # Make sure the URL document belongs to this print session.
    document_ids = {document.id for document in documents}

    if document_id not in document_ids:
        document_id = documents[0].id

    primary_document = next((document for document in documents if document.id == document_id), documents[0])

    # -----------------------------------------------------
    # POST: apply the same print configuration to all files
    # -----------------------------------------------------

    if request.method == "POST":

        paper_size = request.form.get("paper_size", "A4")

        print_type = request.form.get("print_type", "BW")

        print_side = request.form.get("print_side", "SINGLE")

        copies = request.form.get("copies", 1, type=int) or 1

        binding = request.form.get("binding", "NONE")

        copies = max(1, copies)

        # -------------------------------------------------
        # Find the correct printing service.
        # -------------------------------------------------

        service = PrintingService.query.filter_by(
            paper_size=paper_size, print_type=print_type, is_active=True
        ).first()

        if not service:

            flash(
                f"No printing service is available for "
                f"{paper_size} "
                f"{'Color' if print_type == 'COLOR' else 'B&W'}.",
                "danger",
            )

            return render_template(
                "configure_print.html",
                document=primary_document,
                documents=documents,
                service=None,
                breakdown=None,
            )

        # -------------------------------------------------
        # Read page count for each uploaded file.
        #
        # New configuration page can submit:
        # page_count_<document_id>
        #
        # The old configuration page's:
        # page_count
        #
        # is also supported for compatibility.
        # -------------------------------------------------

        total_page_count = 0

        for document in documents:

            field_name = f"page_count_{document.id}"

            page_count = request.form.get(field_name, type=int)

            # Backward compatibility with old template.
            if page_count is None:
                page_count = request.form.get("page_count", document.page_count, type=int)

            page_count = max(1, page_count or document.page_count or 1)

            document.page_count = page_count

            total_page_count += page_count

        # -------------------------------------------------
        # Calculate total preview price for all uploaded files.
        # -------------------------------------------------

        breakdown = compute_print_price(
            service, paper_size, print_type, print_side, copies, binding, total_page_count
        )

        # -------------------------------------------------
        # Add every uploaded document to the cart.
        # -------------------------------------------------

        for document in documents:

            add_printing_item_to_cart(
                user, document, service, paper_size, print_type, print_side, copies, binding, document.page_count
            )

        db.session.commit()

        # Print session is complete.
        session.pop(PRINT_DOCUMENT_SESSION_KEY, None)

        flash(
            f"{len(documents)} print file"
            f"{'' if len(documents) == 1 else 's'} "
            "added to your cart successfully.",
            "success",
        )

        return redirect(url_for("view_cart"))

    # -----------------------------------------------------
    # GET: default configuration.
    # -----------------------------------------------------

    paper_size = "A4"
    print_type = "BW"
    print_side = "SINGLE"
    copies = 1
    binding = "NONE"

    service = PrintingService.query.filter_by(paper_size=paper_size, print_type=print_type, is_active=True).first()

    total_page_count = sum(max(1, document.page_count or 1) for document in documents)

    breakdown = None

    if service:

        breakdown = compute_print_price(
            service, paper_size, print_type, print_side, copies, binding, total_page_count
        )

    return render_template(
        "configure_print.html",
        document=primary_document,
        documents=documents,
        service=service,
        breakdown=breakdown,
    )


@app.route("/upload/<slug>", methods=["GET", "POST"])
@login_required
def upload_service_document(slug):

    service = PrintingService.query.filter_by(slug=slug, is_active=True).first_or_404()

    user = current_customer()

    if request.method == "POST":

        # Support both new and old upload field names.
        files = request.files.getlist("documents")

        if not files:
            old_file = request.files.get("document")

            if old_file:
                files = [old_file]

        files = [file for file in files if file and file.filename and file.filename.strip()]

        if not files:

            flash("Please choose a file to upload.", "danger")

            return render_template("upload.html", service=service)

        # The old service route remains a single-document flow.
        file = files[0]

        original_name = secure_filename(file.filename)

        if not original_name:

            flash("Invalid filename.", "danger")

            return render_template("upload.html", service=service)

        ok, ext = _allowed_file(original_name)

        if not ok:

            flash("Unsupported file type. " "Allowed: PDF, DOC, DOCX, JPG, JPEG, PNG.", "danger")

            return render_template("upload.html", service=service)

        stored_name = f"{uuid.uuid4().hex}.{ext}"

        upload_folder = current_app.config["UPLOAD_FOLDER"]

        os.makedirs(upload_folder, exist_ok=True)

        dest_path = os.path.join(upload_folder, stored_name)

        try:

            file.save(dest_path)

            file_size = os.path.getsize(dest_path)

            document = UploadedDocument(
                user_id=user.id,
                original_filename=original_name,
                stored_filename=stored_name,
                file_extension=ext,
                file_size_bytes=file_size,
                page_count=request.form.get("page_count", 1, type=int) or 1,
            )

            db.session.add(document)
            db.session.commit()

        except Exception:

            db.session.rollback()

            try:
                if os.path.exists(dest_path):
                    os.remove(dest_path)
            except OSError:
                pass

            current_app.logger.exception("Failed to upload service document.")

            flash("Something went wrong while uploading the file.", "danger")

            return render_template("upload.html", service=service)

        # Store this document as the active print session.
        session[PRINT_DOCUMENT_SESSION_KEY] = [document.id]

        flash("Document uploaded. Now configure your print.", "success")

        return redirect(url_for("configure_print", document_id=document.id))

    return render_template("upload.html", service=service)


# PHOTO
PHOTO_ALLOWED_EXTENSIONS = {"jpg", "jpeg", "png"}


def _allowed_photo_file(filename):
    """Check whether the uploaded file is an allowed image."""

    if "." not in filename:
        return False, ""

    extension = filename.rsplit(".", 1)[1].lower()

    return (extension in PHOTO_ALLOWED_EXTENSIONS, extension)


def _get_user_photo_document(document_id):
    """Return a document only if it belongs to the logged-in user."""

    user = current_customer()

    return UploadedDocument.query.filter_by(id=document_id, user_id=user.id).first()


@app.route("/photo/", methods=["GET", "POST"])
@login_required
def upload_photo():

    user = current_customer()

    if request.method == "POST":

        file = request.files.get("photo")

        if not file or not file.filename:

            flash("Please choose a photo to upload.", "danger")

            return render_template("photo_upload.html")

        original_name = secure_filename(file.filename)

        if not original_name:

            flash("Invalid filename.", "danger")

            return render_template("photo_upload.html")

        allowed, extension = _allowed_photo_file(original_name)

        if not allowed:

            flash("Please upload a JPG, JPEG or PNG image.", "danger")

            return render_template("photo_upload.html")

        upload_folder = current_app.config["UPLOAD_FOLDER"]

        os.makedirs(upload_folder, exist_ok=True)

        stored_name = f"{uuid.uuid4().hex}.{extension}"

        destination = os.path.join(upload_folder, stored_name)

        try:

            file.save(destination)

            file_size = os.path.getsize(destination)

            document = UploadedDocument(
                user_id=user.id,
                original_filename=original_name,
                stored_filename=stored_name,
                file_extension=extension,
                file_size_bytes=file_size,
                page_count=1,
            )

            db.session.add(document)

            db.session.commit()

        except Exception:

            db.session.rollback()

            try:

                if os.path.exists(destination):
                    os.remove(destination)

            except OSError:
                pass

            current_app.logger.exception("Failed to upload photo.")

            flash("Something went wrong while uploading the photo.", "danger")

            return render_template("photo_upload.html")

        flash("Photo uploaded successfully. Configure your photo.", "success")

        return redirect(url_for("configure_photo", document_id=document.id))

    return render_template("photo_upload.html")


@app.route("/photo/configure/<int:document_id>", methods=["GET", "POST"])
@login_required
def configure_photo(document_id):

    document = _get_user_photo_document(document_id)

    if not document:

        flash("Photo not found.", "danger")

        return redirect(url_for("upload_photo"))

    if request.method == "POST":

        photo_size = request.form.get("photo_size", "4x6")

        frame = request.form.get("frame", "NONE")

        quantity = request.form.get("quantity", 1, type=int) or 1

        quantity = max(1, min(100, quantity))

        try:

            breakdown = compute_photo_price(photo_size, frame, quantity)

        except ValueError as e:

            flash(str(e), "danger")

            return render_template(
                "photo_configure.html",
                document=document,
                breakdown=None,
                selected_size=photo_size,
                selected_frame=frame,
                quantity=quantity,
            )

        add_photo_item_to_cart(
            user=current_customer(),
            document=document,
            photo_size=photo_size,
            frame=frame,
            quantity=quantity,
            computed_total=breakdown["total"],
        )

        flash("Photo added to your cart successfully.", "success")

        return redirect(url_for("view_cart"))

    # --------------------------------------------------------
    # GET
    # --------------------------------------------------------

    photo_size = "4x6"
    frame = "NONE"
    quantity = 1

    breakdown = compute_photo_price(photo_size, frame, quantity)

    return render_template(
        "photo_configure.html",
        document=document,
        breakdown=breakdown,
        selected_size=photo_size,
        selected_frame=frame,
        quantity=quantity,
    )


# PASSPORT PHOTO
PASSPORT_ALLOWED_EXTENSIONS = {"jpg", "jpeg", "png"}


def _allowed_passport_file(filename):
    """Check whether the uploaded file is an allowed image."""

    if "." not in filename:
        return False, ""

    extension = filename.rsplit(".", 1)[1].lower()

    return (extension in PASSPORT_ALLOWED_EXTENSIONS, extension)


def _get_user_passport_document(document_id):
    """Return a document belonging to the logged-in user."""

    user = current_customer()

    return UploadedDocument.query.filter_by(id=document_id, user_id=user.id).first()


@app.route("/passport-photo/", methods=["GET", "POST"])
@login_required
def upload_passport_photo():

    user = current_customer()

    if request.method == "POST":

        file = request.files.get("photo")

        if not file or not file.filename:

            flash("Please choose a passport photo to upload.", "danger")

            return render_template("passport_photo_upload.html")

        original_name = secure_filename(file.filename)

        if not original_name:

            flash("Invalid filename.", "danger")

            return render_template("passport_photo_upload.html")

        allowed, extension = _allowed_passport_file(original_name)

        if not allowed:

            flash("Please upload a JPG, JPEG or PNG image.", "danger")

            return render_template("passport_photo_upload.html")

        upload_folder = current_app.config["UPLOAD_FOLDER"]

        os.makedirs(upload_folder, exist_ok=True)

        stored_name = f"{uuid.uuid4().hex}.{extension}"

        destination = os.path.join(upload_folder, stored_name)

        try:

            file.save(destination)

            file_size = os.path.getsize(destination)

            document = UploadedDocument(
                user_id=user.id,
                original_filename=original_name,
                stored_filename=stored_name,
                file_extension=extension,
                file_size_bytes=file_size,
                page_count=1,
            )

            db.session.add(document)
            db.session.commit()

        except Exception:

            db.session.rollback()

            try:
                if os.path.exists(destination):
                    os.remove(destination)
            except OSError:
                pass

            current_app.logger.exception("Failed to upload passport photo.")

            flash("Something went wrong while uploading the passport photo.", "danger")

            return render_template("passport_photo_upload.html")

        flash("Passport photo uploaded successfully.", "success")

        return redirect(url_for("configure_passport_photo", document_id=document.id))

    return render_template("passport_photo_upload.html")


@app.route("/passport-photo/configure/<int:document_id>", methods=["GET", "POST"])
@login_required
def configure_passport_photo(document_id):

    document = _get_user_passport_document(document_id)

    if not document:

        flash("Passport photo not found.", "danger")

        return redirect(url_for("upload_passport_photo"))

    if request.method == "POST":

        quantity = request.form.get("quantity", 1, type=int) or 1

        quantity = max(1, min(12, quantity))

        breakdown = compute_passport_photo_price(quantity)

        add_passport_photo_item_to_cart(
            user=current_customer(), document=document, quantity=quantity, computed_total=breakdown["total"]
        )

        flash("Passport photo added to your cart successfully.", "success")

        return redirect(url_for("view_cart"))

    quantity = 1

    breakdown = compute_passport_photo_price(quantity)

    return render_template(
        "passport_photo_configure.html", document=document, breakdown=breakdown, quantity=quantity
    )


# STATIONERY
@app.route("/stationery/")
def list_products():
    category_id = request.args.get("category", type=int)
    query = StationeryProduct.query.filter_by(is_active=True)
    if category_id:
        query = query.filter_by(category_id=category_id)
    products = query.order_by(StationeryProduct.id).all()
    categories = Category.query.filter_by(kind="stationery", is_active=True).order_by(Category.sort_order).all()
    return render_template(
        "stationery.html", products=products, categories=categories, active_category=category_id
    )


@app.route("/stationery/<int:product_id>")
def product_details(product_id):
    product = StationeryProduct.query.filter_by(id=product_id, is_active=True).first_or_404()
    return render_template("product_details.html", product=product)


@app.route("/stationery/<int:product_id>/add-to-cart", methods=["POST"])
@login_required
def add_to_cart(product_id):
    product = StationeryProduct.query.filter_by(id=product_id, is_active=True).first_or_404()
    quantity = request.form.get("quantity", 1, type=int) or 1
    if not product.in_stock():
        flash("Sorry, this item is out of stock.", "danger")
        return redirect(url_for("product_details", product_id=product_id))
    add_stationery_item_to_cart(current_customer(), product, quantity)
    flash(f"{product.name} added to cart.", "success")
    return redirect(url_for("view_cart"))


# CART
@app.route("/cart/")
@login_required
def view_cart():
    user = current_customer()
    cart = get_or_create_cart(user)
    totals = compute_cart_totals(cart)
    return render_template("cart.html", cart=cart, totals=totals)


@app.route("/cart/update/<int:item_id>", methods=["POST"])
@login_required
def update_item(item_id):
    quantity = request.form.get("quantity", 1, type=int) or 0
    update_cart_item_quantity(current_customer(), item_id, quantity)
    return redirect(url_for("view_cart"))


@app.route("/cart/remove/<int:item_id>", methods=["POST"])
@login_required
def remove_item(item_id):
    remove_cart_item(current_customer(), item_id)
    flash("Item removed from cart.", "info")
    return redirect(url_for("view_cart"))


@app.route("/cart/count")
@login_required
def item_count():
    cart = get_or_create_cart(current_customer())
    return jsonify({"count": len(cart.items)})


# CHECKOUT
@app.route("/checkout/", methods=["GET"])
@login_required
def checkout():
    user = current_customer()
    cart = get_or_create_cart(user)
    if not cart.items:
        flash("Your cart is empty.", "warning")
        return redirect(url_for("view_cart"))

    addresses = Address.query.filter_by(user_id=user.id).order_by(Address.is_default.desc()).all()
    coupon_code = session.get("coupon_code")
    coupon = Coupon.query.filter_by(code=coupon_code).first() if coupon_code else None
    summary = compute_order_summary(cart, coupon)

    return render_template("checkout.html", cart=cart, addresses=addresses, summary=summary, applied_coupon=coupon)


@app.route("/checkout/apply-coupon", methods=["POST"])
@login_required
def apply_coupon():
    code = request.form.get("code", "").strip().upper()
    user = current_customer()
    cart = get_or_create_cart(user)
    totals = compute_cart_totals(cart)

    coupon = Coupon.query.filter_by(code=code).first()
    valid, discount, message = validate_coupon(coupon, totals["subtotal"])

    if valid:
        session["coupon_code"] = code
        flash(message, "success")
    else:
        session.pop("coupon_code", None)
        flash(message, "danger")

    return redirect(url_for("checkout"))


@app.route("/checkout/remove-coupon", methods=["POST"])
@login_required
def remove_coupon():
    session.pop("coupon_code", None)
    flash("Coupon removed.", "info")
    return redirect(url_for("checkout"))


@app.route("/checkout/place-order", methods=["POST"])
@login_required
def place_order():
    user = current_customer()
    cart = get_or_create_cart(user)
    address_id = request.form.get("address_id", type=int)
    payment_method = request.form.get("payment_method", "COD")

    address = Address.query.filter_by(id=address_id, user_id=user.id).first()
    if not address:
        flash("Please select a valid delivery address.", "danger")
        return redirect(url_for("checkout"))

    coupon_code = session.get("coupon_code")
    coupon = Coupon.query.filter_by(code=coupon_code).first() if coupon_code else None

    try:
        order = create_order_from_cart(user, cart, address, coupon, payment_method)
    except ValueError as e:
        flash(str(e), "danger")
        return redirect(url_for("checkout"))

    session.pop("coupon_code", None)
    return redirect(url_for("confirmation", order_number=order.order_number))


# ORDERS
@app.route("/orders/confirmation/<order_number>")
@login_required
def confirmation(order_number):
    user = current_customer()
    order = Order.query.filter_by(order_number=order_number, user_id=user.id).first_or_404()
    return render_template("confirmation.html", order=order)


@app.route("/orders/")
@login_required
def my_orders():
    user = current_customer()
    orders = Order.query.filter_by(user_id=user.id).order_by(Order.created_at.desc()).all()
    return render_template("orders.html", orders=orders)


@app.route("/orders/<order_number>")
@login_required
def order_details(order_number):
    user = current_customer()
    order = Order.query.filter_by(order_number=order_number, user_id=user.id).first_or_404()
    timeline = tracking_timeline(order)
    return render_template("order_details.html", order=order, timeline=timeline)


@app.route("/orders/<order_number>/track")
@login_required
def track_order(order_number):
    user = current_customer()
    order = Order.query.filter_by(order_number=order_number, user_id=user.id).first_or_404()
    timeline = tracking_timeline(order)
    return render_template("order_details.html", order=order, timeline=timeline, track_focus=True)


# SUPPORT
@app.route("/support", methods=["GET", "POST"])
@login_required
def support():
    user = current_customer()
    form = SupportForm()
    if request.method == "POST":
        if not form.validate():
            flash("Please fill in the subject and message.", "danger")
        else:
            order = None
            if form.order_number.data:
                order = Order.query.filter_by(order_number=form.order_number.data.upper(), user_id=user.id).first()
            db.session.add(
                Complaint(
                    user_id=user.id,
                    order_id=order.id if order else None,
                    category=form.category.data,
                    subject=form.subject.data,
                    message=form.message.data,
                )
            )
            db.session.commit()
            flash("Your request has been submitted. Our team will get back to you soon.", "success")
            return redirect(url_for("support"))
    my_complaints = Complaint.query.filter_by(user_id=user.id).order_by(Complaint.created_at.desc()).all()
    return render_template(
        "complaints.html",
        complaints=my_complaints,
        support_phone=Setting.get("support_phone", "1800-000-0000"),
        support_email=Setting.get("support_email", "support@printcare.local"),
    )


# CHATBOT
@app.route("/api/chat", methods=["POST"])
def chat():
    data = request.get_json(silent=True) or {}
    message = data.get("message", "")
    session_id = data.get("session_id") or session.get("chat_session_id")

    try:
        result = handle_chat_message(current_customer(), session_id, message)
    except ValueError as e:
        return jsonify({"error": str(e)}), 400

    session["chat_session_id"] = result["session_id"]
    return jsonify(result)


@app.route("/api/chat/suggestions", methods=["GET"])
def chat_suggestions():
    return jsonify({"suggestions": get_quick_suggestions()})


# ADMIN
SETTINGS_FIELDS = [
    ("minimum_order_value", "Minimum order value (Rs.)"),
    ("free_delivery_threshold", "Free delivery threshold (Rs.)"),
    ("delivery_charge", "Delivery charge (Rs.)"),
    ("spiral_binding_price", "Spiral binding price (Rs.)"),
    ("support_phone", "Support phone"),
    ("support_email", "Support email"),
    ("application_name", "Application name"),
]


@app.route("/admin/logout", methods=["POST"])
def admin_logout():
    if current_admin():
        logout_user()
    return redirect(url_for("admin_login"))


@app.route("/admin/")
@app.route("/admin/dashboard")
@admin_required
def admin_dashboard():
    stats = {
        "total_orders": Order.query.count(),
        "pending_orders": Order.query.filter(Order.status.in_(["Pending", "Confirmed", "Printing"])).count(),
        "completed_orders": Order.query.filter_by(status="Delivered").count(),
        "total_customers": User.query.count(),
        "total_products": StationeryProduct.query.count(),
        "total_services": PrintingService.query.count(),
        "total_revenue": db.session.query(func.coalesce(func.sum(Order.total_amount), 0))
        .filter(Order.status != "Cancelled")
        .scalar(),
    }
    recent_orders = Order.query.order_by(Order.created_at.desc()).limit(8).all()
    return render_template("admin/dashboard.html", stats=stats, recent_orders=recent_orders)


@app.route("/admin/orders")
@admin_required
def admin_orders():
    status_filter = request.args.get("status")
    query = Order.query
    if status_filter:
        query = query.filter_by(status=status_filter)
    order_list = query.order_by(Order.created_at.desc()).all()
    return render_template(
        "admin/orders.html", orders=order_list, statuses=ORDER_STATUSES, active_status=status_filter
    )


@app.route("/admin/orders/<order_number>")
@admin_required
def admin_order_details(order_number):
    order = Order.query.filter_by(order_number=order_number).first_or_404()
    return render_template("admin/order_details.html", order=order, statuses=ORDER_STATUSES)


@app.route("/admin/orders/<order_number>/status", methods=["POST"])
@admin_required
def admin_update_status(order_number):
    order = Order.query.filter_by(order_number=order_number).first_or_404()
    new_status = request.form.get("status")
    try:
        update_order_status(order, new_status)
        flash("Order status updated.", "success")
    except ValueError as e:
        flash(str(e), "danger")
    return redirect(url_for("admin_order_details", order_number=order_number))


@app.route("/admin/customers")
@admin_required
def admin_customers():
    user_list = User.query.order_by(User.created_at.desc()).all()
    return render_template("admin/customers.html", customers=user_list)


@app.route("/admin/categories", methods=["GET", "POST"])
@admin_required
def admin_categories():
    if request.method == "POST":
        category = Category(
            name=request.form.get("name", "").strip(),
            kind=request.form.get("kind", "printing"),
            icon=request.form.get("icon", "folder"),
            sort_order=request.form.get("sort_order", 0, type=int),
        )
        db.session.add(category)
        db.session.commit()
        flash("Category created.", "success")
        return redirect(url_for("admin_categories"))
    category_list = Category.query.order_by(Category.kind, Category.sort_order).all()
    return render_template("admin/categories.html", categories=category_list)


@app.route("/admin/categories/<int:category_id>/delete", methods=["POST"])
@admin_required
def admin_delete_category(category_id):
    category = Category.query.get_or_404(category_id)
    db.session.delete(category)
    db.session.commit()
    flash("Category deleted.", "info")
    return redirect(url_for("admin_categories"))


@app.route("/admin/printing-services", methods=["GET", "POST"])
@admin_required
def admin_printing_services():
    if request.method == "POST":
        service_id = request.form.get("id", type=int)
        service = PrintingService.query.get(service_id) if service_id else None
        # Saving an existing slug updates that row instead of creating a duplicate.
        service = service or PrintingService.query.filter_by(slug=request.form.get("slug", "").strip().lower().replace(" ", "-")).first() or PrintingService()

        service.name = request.form.get("name", "").strip()
        service.slug = request.form.get("slug", "").strip().lower().replace(" ", "-")
        service.category_id = request.form.get("category_id", type=int)
        service.description = request.form.get("description", "").strip()
        service.paper_size = request.form.get("paper_size") or None
        service.print_type = request.form.get("print_type") or None
        service.price_per_page = request.form.get("price_per_page", 0, type=float)
        service.double_side_extra = request.form.get("double_side_extra", 0, type=float)
        service.is_configurable = request.form.get("is_configurable") == "on"
        flat_price = request.form.get("flat_price")
        service.flat_price = float(flat_price) if flat_price else None
        service.is_active = request.form.get("is_active") == "on"

        db.session.add(service)
        db.session.commit()
        flash("Printing service saved.", "success")
        return redirect(url_for("admin_printing_services"))

    services = PrintingService.query.order_by(PrintingService.name).all()
    categories = Category.query.filter_by(kind="printing").all()
    return render_template("admin/printing_services.html", services=services, categories=categories)


@app.route("/admin/printing-services/<int:service_id>/delete", methods=["POST"])
@admin_required
def admin_delete_printing_service(service_id):
    service = PrintingService.query.get_or_404(service_id)
    db.session.delete(service)
    db.session.commit()
    flash("Printing service deleted.", "info")
    return redirect(url_for("admin_printing_services"))


@app.route("/admin/stationery", methods=["GET", "POST"])
@admin_required
def admin_stationery():
    if request.method == "POST":
        product_id = request.form.get("id", type=int)
        product = StationeryProduct.query.get(product_id) if product_id else StationeryProduct()

        product.name = request.form.get("name", "").strip()
        product.category_id = request.form.get("category_id", type=int)
        product.description = request.form.get("description", "").strip()
        product.price = request.form.get("price", 0, type=float)
        product.stock = request.form.get("stock", 0, type=int)
        product.is_active = request.form.get("is_active") == "on"

        if not product_id:
            db.session.add(product)
        db.session.commit()
        flash("Stationery product saved.", "success")
        return redirect(url_for("admin_stationery"))

    products = StationeryProduct.query.order_by(StationeryProduct.name).all()
    categories = Category.query.filter_by(kind="stationery").all()
    return render_template("admin/stationery.html", products=products, categories=categories)


@app.route("/admin/stationery/<int:product_id>/delete", methods=["POST"])
@admin_required
def admin_delete_stationery(product_id):
    product = StationeryProduct.query.get_or_404(product_id)
    db.session.delete(product)
    db.session.commit()
    flash("Product deleted.", "info")
    return redirect(url_for("admin_stationery"))


@app.route("/admin/coupons", methods=["GET", "POST"])
@admin_required
def admin_coupons():
    if request.method == "POST":
        coupon_id = request.form.get("id", type=int)
        coupon = Coupon.query.get(coupon_id) if coupon_id else None
        # Saving an existing code updates that row instead of creating a duplicate.
        coupon = coupon or Coupon.query.filter_by(code=request.form.get("code", "").strip().upper()).first() or Coupon()

        coupon.code = request.form.get("code", "").strip().upper()
        coupon.discount_type = request.form.get("discount_type", "PERCENT")
        coupon.discount_value = request.form.get("discount_value", 0, type=float)
        coupon.minimum_order_value = request.form.get("minimum_order_value", 0, type=float)
        max_discount = request.form.get("maximum_discount")
        coupon.maximum_discount = float(max_discount) if max_discount else None
        coupon.active = request.form.get("active") == "on"
        expiry = request.form.get("expiry_date")
        coupon.expiry_date = datetime.fromisoformat(expiry) if expiry else None

        db.session.add(coupon)
        db.session.commit()
        flash("Coupon saved.", "success")
        return redirect(url_for("admin_coupons"))

    coupon_list = Coupon.query.order_by(Coupon.created_at.desc()).all()
    return render_template("admin/coupons.html", coupons=coupon_list)


@app.route("/admin/coupons/<int:coupon_id>/delete", methods=["POST"])
@admin_required
def admin_delete_coupon(coupon_id):
    coupon = Coupon.query.get_or_404(coupon_id)
    db.session.delete(coupon)
    db.session.commit()
    flash("Coupon deleted.", "info")
    return redirect(url_for("admin_coupons"))


@app.route("/admin/complaints")
@admin_required
def admin_complaints():
    complaint_list = Complaint.query.order_by(Complaint.created_at.desc()).all()
    return render_template("admin/complaints.html", complaints=complaint_list)


@app.route("/admin/complaints/<int:complaint_id>/status", methods=["POST"])
@admin_required
def admin_update_complaint_status(complaint_id):
    complaint = Complaint.query.get_or_404(complaint_id)
    complaint.status = request.form.get("status", complaint.status)
    db.session.commit()
    flash("Complaint updated.", "success")
    return redirect(url_for("admin_complaints"))


@app.route("/admin/reports")
@admin_required
def admin_reports():
    revenue_by_status = (
        db.session.query(Order.status, func.count(Order.id), func.coalesce(func.sum(Order.total_amount), 0))
        .group_by(Order.status)
        .all()
    )
    return render_template("admin/reports.html", revenue_by_status=revenue_by_status)


@app.route("/admin/settings", methods=["GET", "POST"])
@admin_required
def admin_settings():
    if request.method == "POST":
        for key, label in SETTINGS_FIELDS:
            value = request.form.get(key, "")
            Setting.set(key, value, label)
        db.session.commit()
        flash("Settings updated.", "success")
        return redirect(url_for("admin_settings"))

    current_values = {key: Setting.get(key, "") for key, _ in SETTINGS_FIELDS}
    return render_template("admin/settings.html", fields=SETTINGS_FIELDS, values=current_values)


@app.route("/admin/login", methods=["GET", "POST"])
def admin_login():
    if current_admin():
        return redirect(url_for("admin_dashboard"))
    form = AdminLoginForm()
    if request.method == "POST":
        admin = None
        if form.validate():
            admin = Admin.query.filter(func.lower(Admin.username) == form.username.data.lower()).first()
        if admin and admin.check_password(form.password.data):
            session.clear()
            login_user(admin)
            return redirect(url_for("admin_dashboard"))
        flash("Invalid admin credentials.", "danger")
    return render_template("admin/login.html")


# ERROR HANDLERS
@app.errorhandler(404)
def page_not_found(error):
    return (
        render_template("error.html", code=404, title="Page Not Found", message="We couldn't find that page."),
        404,
    )


@app.errorhandler(500)
def internal_server_error(error):
    db.session.rollback()
    return (
        render_template(
            "error.html",
            code=500,
            title="Something Went Wrong",
            message="Something went wrong on our end. Please try again shortly.",
        ),
        500,
    )


if __name__ == "__main__":
    app.run(debug=os.environ.get("FLASK_ENV") != "production")
