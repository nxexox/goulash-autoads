from django import forms

from .models import Business


class SiteForm(forms.ModelForm):
    site_url = forms.URLField(
        label="Адрес сайта",
        assume_scheme="https",  # "salon.ru" → https://salon.ru
        widget=forms.TextInput(attrs={"placeholder": "ваш-сайт.ru", "autofocus": True}),
    )

    class Meta:
        model = Business
        fields = ["site_url"]
