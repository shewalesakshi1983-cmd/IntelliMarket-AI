"""Validated controls for dataset cleaning."""

from flask_wtf import FlaskForm
from wtforms import (
    BooleanField,
    HiddenField,
    SelectField,
    SelectMultipleField,
    StringField,
    SubmitField,
)
from wtforms.validators import AnyOf, Length, Optional

from .engine import CONVERSION_TYPES, MISSING_STRATEGIES


class CleaningForm(FlaskForm):
    """Cleaning choices are revalidated on preview and apply requests."""

    columns = SelectMultipleField(
        "Columns to clean",
        choices=[],
        validators=[Optional()],
    )
    remove_duplicates = BooleanField("Remove duplicate rows")
    missing_strategy = SelectField(
        "Missing-value strategy",
        choices=[
            ("none", "Leave missing values unchanged"),
            ("drop_rows", "Remove rows with missing values"),
            ("mean", "Fill with column mean"),
            ("median", "Fill with column median"),
            ("mode", "Fill with column mode"),
            ("constant", "Fill with a value"),
        ],
        validators=[AnyOf(sorted(MISSING_STRATEGIES))],
        default="none",
    )
    fill_value = StringField(
        "Fill value",
        validators=[Optional(), Length(max=256)],
    )
    conversion_type = SelectField(
        "Convert selected columns to",
        choices=[
            ("none", "Do not convert types"),
            ("string", "Text"),
            ("integer", "Integer"),
            ("float", "Decimal number"),
            ("datetime", "Date and time"),
            ("boolean", "Boolean"),
        ],
        validators=[AnyOf(sorted(CONVERSION_TYPES))],
        default="none",
    )
    output_format = SelectField(
        "Save cleaned copy as",
        choices=[("csv", "CSV"), ("xlsx", "Excel (.xlsx)")],
        validators=[AnyOf(["csv", "xlsx"])],
        default="csv",
    )
    preview_token = HiddenField()
    preview = SubmitField("Preview changes")
