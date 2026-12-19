"""Validated, CSRF-protected authentication forms."""

from flask_wtf import FlaskForm
from wtforms import PasswordField, StringField, SubmitField
from wtforms.validators import DataRequired, Email, Length


class RegistrationForm(FlaskForm):
    """Fields and validation for creating an account."""

    username = StringField(
        "Username",
        validators=[DataRequired(), Length(min=3, max=80)],
    )
    email = StringField(
        "Email address",
        validators=[DataRequired(), Email(), Length(max=320)],
    )
    password = PasswordField(
        "Password",
        validators=[DataRequired(), Length(min=12, max=128)],
    )
    submit = SubmitField("Create account")


class LoginForm(FlaskForm):
    """Fields and validation for signing in."""

    identifier = StringField(
        "Username or email",
        validators=[DataRequired(), Length(max=320)],
    )
    password = PasswordField(
        "Password",
        validators=[DataRequired(), Length(max=128)],
    )
    submit = SubmitField("Log in")
