"""Validated forms for workspace management."""

from flask_wtf import FlaskForm
from wtforms import StringField, SubmitField, TextAreaField
from wtforms.validators import DataRequired, Length, Optional


class WorkspaceForm(FlaskForm):
    """Fields shared by workspace creation and editing."""

    name = StringField(
        "Workspace name",
        validators=[DataRequired(), Length(max=120)],
    )
    description = TextAreaField(
        "Description",
        validators=[Optional(), Length(max=2000)],
    )
    submit = SubmitField("Save workspace")
