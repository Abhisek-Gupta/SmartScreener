from django import forms
from django.contrib.auth import password_validation


class AdminForm(forms.Form):
    """The one account of the copy."""
    username = forms.CharField(initial="admin", max_length=150)
    password1 = forms.CharField(label="Password", widget=forms.PasswordInput, strip=False,
                                help_text=password_validation.password_validators_help_text_html())
    password2 = forms.CharField(label="Password again", widget=forms.PasswordInput, strip=False)

    def clean(self):
        data = super().clean()
        if data.get("password1") != data.get("password2"):
            raise forms.ValidationError("The two passwords differ.")
        if data.get("password1"):
            password_validation.validate_password(data["password1"])
        return data


class MultipleFileInput(forms.ClearableFileInput):
    allow_multiple_selected = True


class MultipleFileField(forms.FileField):
    """Several files in one field; the cleaned value is a list."""
    widget = MultipleFileInput

    def clean(self, data, initial=None):
        one = super().clean
        return [one(d, initial) for d in data] if isinstance(data, (list, tuple)) else [one(data, initial)]


class ListFilesForm(forms.Form):
    files = MultipleFileField(label="Files", help_text="CSV files as the exchanges give them; any name")
    day = forms.DateField(required=False, label="Date of the lists", widget=forms.DateInput(attrs={"type": "date"}),
                          help_text="Empty: today. Only for files whose name has no date")


class FilingFilesForm(forms.Form):
    files = MultipleFileField(label="Files", help_text="XBRL (.xml) or inline XBRL (.html, .xhtml)")
