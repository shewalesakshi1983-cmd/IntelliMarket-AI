"""Dataset upload form."""

from flask_wtf import FlaskForm
from flask_wtf.file import FileField, FileRequired
from wtforms import StringField, SubmitField
from wtforms.validators import DataRequired, Length


class DatasetUploadForm(FlaskForm):
    """Fields for uploading a dataset to a selected workspace."""

    name = StringField(
        "Dataset name",
        validators=[DataRequired(), Length(max=160)],
    )
    file = FileField(
        "CSV or Excel file",
        validators=[FileRequired(message="Choose a file to upload.")],
    )
    submit = SubmitField("Upload dataset")
