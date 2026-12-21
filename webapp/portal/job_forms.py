"""The start forms of the Jobs page. Each turns into the request a queued job keeps (webapp/analysis/worker.py)."""

import re

from django import forms


def _words(text: str) -> list[str]:
    return [w for w in re.split(r"[\s,;]+", text.strip()) if w]


class ImportForm(forms.Form):
    """New files in archives/ and Watchlist/ are imported; then every company with a new filing, a correction or changed rules is calculated again,
    also when no file is new (after an update of the program)."""
    force = forms.BooleanField(required=False, label="Read every filing again, and calculate every company again")

    def request(self) -> dict:
        return {"force": self.cleaned_data["force"]}


class ValueForm(forms.Form):
    symbols = forms.CharField(required=False, label="Companies", help_text="empty: all with ratios")
    offline = forms.BooleanField(required=False, label="Stored prices only")
    force = forms.BooleanField(required=False, label="Also if nothing changed")

    def request(self) -> dict:
        d = self.cleaned_data
        return {"symbols": _words(d["symbols"]), "offline": d["offline"], "force": d["force"]}


class UpdateForm(forms.Form):
    offline = forms.BooleanField(required=False, label="Stored prices only")
    force = forms.BooleanField(required=False, label="Everything again")

    def request(self) -> dict:
        d = self.cleaned_data
        return {"offline": d["offline"], "force": d["force"]}


class NoFields(forms.Form):
    def request(self) -> dict:
        return {}


FORMS = {"import": ("Import new filings, and calculate again what changed (also after a program update)", ImportForm),
         "prices": ("Fetch prices from Yahoo (all listed companies, values nothing)", NoFields),
         "value": ("Default values", ValueForm), "update": ("Update everything", UpdateForm), "backup": ("Backup", NoFields),
         "load_lists": ("Load the company lists", NoFields), "load_actions": ("Corporate actions from the exchanges' files", NoFields)}
