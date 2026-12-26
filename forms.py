"""Flask-WTF forms. The templates keep their own HTML; field names here match the inputs."""
from flask_wtf import FlaskForm
from wtforms import BooleanField, PasswordField, StringField, TextAreaField
from wtforms.validators import DataRequired, EqualTo, Length, Regexp

EMAIL_PATTERN = r"^[^@\s]+@[^@\s]+\.[^@\s]+$"


def strip(value):
    return value.strip() if value else ""


def lower(value):
    return value.lower() if value else ""


# ACCOUNT FORMS
class RegisterForm(FlaskForm):
    full_name = StringField(filters=[strip], validators=[DataRequired("Full name is required.")])
    email = StringField(filters=[strip, lower], validators=[Regexp(EMAIL_PATTERN, message="Enter a valid email address.")])
    phone = StringField(filters=[strip], validators=[Regexp(r"^\d{10}$", message="Enter a valid 10-digit phone number.")])
    password = PasswordField(validators=[Length(min=6, message="Password must be at least 6 characters.")])
    confirm_password = PasswordField(validators=[EqualTo("password", message="Passwords do not match.")])


class OTPForm(FlaskForm):
    otp = StringField(filters=[strip], validators=[Regexp(r"^\d{6}$", message="Enter the 6-digit verification code.")])


class LoginForm(FlaskForm):
    identifier = StringField(filters=[strip, lower], validators=[DataRequired()])
    password = PasswordField(validators=[DataRequired()])


class ChangePasswordForm(FlaskForm):
    current_password = PasswordField()
    new_password = PasswordField(validators=[Length(min=6, message="New password must be at least 6 characters.")])
    confirm_password = PasswordField(validators=[EqualTo("new_password", message="New passwords do not match.")])


class AddressForm(FlaskForm):
    label = StringField(default="Home")
    contact_name = StringField(filters=[strip], validators=[DataRequired()])
    contact_phone = StringField(filters=[strip], validators=[DataRequired()])
    line1 = StringField(filters=[strip], validators=[DataRequired()])
    line2 = StringField(filters=[strip])
    city = StringField(filters=[strip], validators=[DataRequired()])
    state = StringField(filters=[strip], validators=[DataRequired()])
    pincode = StringField(filters=[strip], validators=[DataRequired()])
    is_default = BooleanField()


class SupportForm(FlaskForm):
    category = StringField(default="Other")
    subject = StringField(filters=[strip], validators=[DataRequired()])
    message = TextAreaField(filters=[strip], validators=[DataRequired()])
    order_number = StringField(filters=[strip])


# ADMIN FORMS
class AdminLoginForm(FlaskForm):
    username = StringField(filters=[strip], validators=[DataRequired()])
    password = PasswordField(validators=[DataRequired()])
