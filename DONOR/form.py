import re

from django import forms
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError
from django.forms.utils import pretty_name
from django.utils import timezone
from django.utils.html import format_html

from .models import (
    ATTENDANT_PROOF_TYPES,
    PROOF_ALLOWED_EXTENSIONS,
    PROOF_MAX_BYTES,
    REQUESTER_TYPES,
    Doner,
    Requester,
    RequesterNeed,
)


# ---------------------------------------------------------------------------
# Shared form behaviour
# ---------------------------------------------------------------------------
_FORBIDDEN_TEXT = re.compile(r"[<>]")
_CONTROL_CHARS = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


class SafeFormMixin:
    """
    * Adds a red * after the label of every required field.
    * Cleans every free-text field: control characters are removed and HTML
      angle brackets are rejected, so markup can never be stored. (Django
      templates also escape output - this is defence in depth.)
    """

    # Fields that are enforced in clean() although the field itself is optional.
    star_fields = ()

    def add_required_stars(self):
        for name, field in self.fields.items():
            if getattr(field, "_star_added", False):
                continue
            if field.required or name in self.star_fields:
                label = field.label or pretty_name(name)
                field.label = format_html(
                    '{}<span class="req" title="Required" aria-hidden="true"> *</span>', label
                )
                field._star_added = True

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.add_required_stars()

    def clean(self):
        cleaned = super().clean()
        for name, value in list(cleaned.items()):
            field = self.fields.get(name)
            if (
                not isinstance(value, str)
                or field is None
                or isinstance(field.widget, forms.PasswordInput)
            ):
                continue
            value = _CONTROL_CHARS.sub("", value).strip()
            if _FORBIDDEN_TEXT.search(value):
                self.add_error(name, "The characters < and > are not allowed.")
            cleaned[name] = value
        return cleaned


def _validate_new_password(password, field_name, form):
    """Run Django's password validators (length, common passwords, ...)."""
    try:
        validate_password(password)
    except ValidationError as exc:
        form.add_error(field_name, exc)


class DonerForm(SafeFormMixin, forms.ModelForm):
    password = forms.CharField(
        label='Password',
        widget=forms.PasswordInput(
            attrs={
                'placeholder': 'Choose a password',
                'class': 'password-input',
            }
        ),
        min_length=8,
    )

    confirm_password = forms.CharField(
        label='Confirm password',
        widget=forms.PasswordInput(
            attrs={
                'placeholder': 'Re-enter your password',
                'class': 'password-input',
            }
        ),
    )

    class Meta:
        model = Doner
        # unavailable_until / cooldown_reminder_due_on are calculated from the
        # last donation date (Doner.apply_donation_cooldown) - never typed in.
        exclude = [
            'latitude', 'longitude', 'password',
            'unavailable_until', 'cooldown_reminder_due_on',
        ]
        widgets = {
            'last_donation_date': forms.DateInput(attrs={'type': 'date', 'max': ''}),
            'approximate_location': forms.TextInput(
                attrs={'placeholder': 'e.g. Johar Town, Lahore'}
            ),
            'email': forms.EmailInput(
                attrs={'placeholder': 'Email - used to log in'}
            ),
            'phone': forms.TextInput(
                attrs={'placeholder': 'Optional - e.g. 03001234567'}
            ),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # The browser's date picker cannot choose a day in the future.
        self.fields['last_donation_date'].widget.attrs['max'] = timezone.localdate().isoformat()
        self.fields['last_donation_date'].help_text = (
            'Optional. If you gave blood before, your next-donation reminder date '
            'is calculated automatically (2 months later).'
        )

    def clean_last_donation_date(self):
        value = self.cleaned_data.get('last_donation_date')
        if value and value > timezone.localdate():
            raise ValidationError('The last donation date cannot be in the future.')
        return value

    def clean_age(self):
        age = self.cleaned_data.get('age')
        if age is not None and not 18 <= age <= 65:
            raise ValidationError('Donors must be between 18 and 65 years old.')
        return age

    def clean_phone(self):
        phone = (self.cleaned_data.get('phone') or '').strip()
        if phone and not re.fullmatch(r'[0-9+\-\s()]{7,20}', phone):
            raise ValidationError('Enter a valid phone number.')
        return phone or None

    def clean(self):
        cleaned_data = super().clean()
        password = cleaned_data.get('password')
        confirm_password = cleaned_data.get('confirm_password')

        if password and confirm_password and password != confirm_password:
            self.add_error(
                'confirm_password',
                "Passwords do not match."
            )
        elif password:
            _validate_new_password(password, 'password', self)

        return cleaned_data


def compress_proof_image(uploaded, extension):
    """
    Shrink uploaded proof photos (max 1600 px, re-encoded) so storage and page
    weight stay small. PDFs and anything Pillow cannot read are returned as-is.
    """
    if extension not in ("jpg", "jpeg", "png", "webp"):
        return uploaded
    try:
        from io import BytesIO

        from django.core.files.uploadedfile import InMemoryUploadedFile
        from PIL import Image, ImageOps

        image = ImageOps.exif_transpose(Image.open(uploaded))
        image.thumbnail((1600, 1600))
        buffer = BytesIO()
        if extension == "png":
            image.save(buffer, format="PNG", optimize=True)
            content_type = "image/png"
        elif extension == "webp":
            image.save(buffer, format="WEBP", quality=80, method=6)
            content_type = "image/webp"
        else:
            image.convert("RGB").save(buffer, format="JPEG", quality=80, optimize=True)
            content_type = "image/jpeg"
        if buffer.tell() >= uploaded.size:  # never make a file bigger
            uploaded.seek(0)
            return uploaded
        buffer.seek(0)
        return InMemoryUploadedFile(
            buffer, "proof_document", uploaded.name, content_type, buffer.tell(), None
        )
    except Exception:  # corrupt / unsupported image: keep the original upload
        uploaded.seek(0)
        return uploaded


class RequesterForm(SafeFormMixin, forms.ModelForm):

    """
    Requester REGISTRATION: verification details only.

    Blood group, units, urgency, patient, date etc. are NOT collected here.
    They belong to the blood request created after an admin approves
    the requester.
    """

    password = forms.CharField(
        label="Password",
        widget=forms.PasswordInput(
            attrs={
                "placeholder": "Choose a password",
                "class": "password-input",
            }
        ),
        min_length=8,
    )

    confirm_password = forms.CharField(
        label="Confirm password",
        widget=forms.PasswordInput(
            attrs={
                "placeholder": "Re-enter your password",
                "class": "password-input",
            }
        ),
    )

    field_order = [
        "requester_type",
        "contact_name",
        "email",
        "phone",
        "hospital_name",
        "city",
        "proof_type",
        "proof_document",
        "password",
        "confirm_password",
    ]

    class Meta:

        model = Requester

        fields = [
            "requester_type",
            "contact_name",
            "email",
            "phone",
            "hospital_name",
            "city",
            "proof_type",
            "proof_document",
        ]

        widgets = {

            "email": forms.EmailInput(
                attrs={
                    "placeholder": "Email - used to log in",
                }
            ),

            "phone": forms.TextInput(
                attrs={
                    "placeholder": "e.g. 03001234567",
                }
            ),

            "hospital_name": forms.TextInput(
                attrs={
                    "placeholder": "e.g. Shaukat Khanum Hospital",
                }
            ),
        }

    def __init__(self, *args, **kwargs):

        super().__init__(*args, **kwargs)

        self.fields["phone"].required = True
        # Everybody must upload a document. Attendants show a hospital document
        # (admission slip etc.), organisations their licence / registration.
        # Which types are allowed depends on requester_type, so it is enforced
        # in clean() / clean_proof_document().
        self.fields["requester_type"].required = False
        self.fields["requester_type"].label = "I am registering as"
        self.fields["contact_name"].label = "Your name / contact person"
        self.fields["proof_type"].required = False
        self.fields["proof_document"].required = False
        self.fields["hospital_name"].help_text = (
            "Patient attendants: the hospital where the patient is admitted. "
            "Organisations: your hospital / blood bank / NGO name."
        )

        self.fields["proof_type"].label = "Proof / document type"

        self.fields["proof_document"].label = "Upload proof document"

        self.fields["proof_document"].help_text = (
            "PDF, JPG, JPEG, PNG or WEBP. Maximum size 5 MB."
        )

        # These are optional on the field but mandatory in clean().
        self.star_fields = ("requester_type", "proof_type", "proof_document")
        self.add_required_stars()

    def clean_requester_type(self):
        value = (self.cleaned_data.get("requester_type") or "").strip()
        valid = {key for key, _ in REQUESTER_TYPES}
        # Older clients that never send the field keep the original behaviour.
        return value if value in valid else "hospital"

    def clean_phone(self):

        phone = (
            self.cleaned_data.get("phone") or ""
        ).strip()

        digits = [
            c for c in phone
            if c.isdigit()
        ]

        if (
            not re.fullmatch(
                r"[0-9+\-\s()]{7,20}",
                phone
            )
            or len(digits) < 7
        ):
            raise ValidationError(
                "Enter a valid phone number."
            )

        return phone

    def clean_proof_document(self):

        uploaded = self.cleaned_data.get(
            "proof_document"
        )

        if not uploaded:
            if self.cleaned_data.get("requester_type") == "attendant":
                raise ValidationError(
                    "Please upload a hospital document (admission slip, "
                    "doctor's blood slip or hospital request letter)."
                )
            raise ValidationError(
                "Please upload a proof document."
            )

        name = getattr(
            uploaded,
            "name",
            ""
        ) or ""

        extension = (
            name.rsplit(".", 1)[-1].lower()
            if "." in name
            else ""
        )

        if extension not in PROOF_ALLOWED_EXTENSIONS:

            raise ValidationError(
                "Invalid document type. Upload a PDF, JPG, JPEG, PNG or WEBP file."
            )

        size = getattr(
            uploaded,
            "size",
            0
        ) or 0

        if size <= 0:

            raise ValidationError(
                "The uploaded file is empty."
            )

        if size > PROOF_MAX_BYTES:

            raise ValidationError(
                "Document is too large. Maximum size is 5 MB."
            )

        content_type = (
            getattr(
                uploaded,
                "content_type",
                ""
            ) or ""
        ).lower()

        allowed_types = {
            "application/pdf",
            "image/jpeg",
            "image/jpg",
            "image/png",
            "image/webp",
            "application/octet-stream",
        }

        if (
            content_type
            and content_type not in allowed_types
        ):

            raise ValidationError(
                "Invalid or unsupported document format."
            )

        header = uploaded.read(8)

        uploaded.seek(0)

        if (
            extension == "pdf"
            and not header.startswith(b"%PDF")
        ):

            raise ValidationError(
                "The file does not look like a valid PDF."
            )

        if (
            extension in ("jpg", "jpeg")
            and not header.startswith(b"\xff\xd8")
        ):

            raise ValidationError(
                "The file does not look like a valid JPEG image."
            )

        if (
            extension == "png"
            and not header.startswith(b"\x89PNG")
        ):

            raise ValidationError(
                "The file does not look like a valid PNG image."
            )

        if (
            extension == "webp"
            and b"WEBP" not in header
        ):

            raise ValidationError(
                "The file does not look like a valid WEBP image."
            )

        return compress_proof_image(uploaded, extension)

    def clean(self):

        cleaned_data = super().clean()

        requester_type = cleaned_data.get("requester_type")

        if requester_type == "attendant":
            if not (cleaned_data.get("contact_name") or "").strip():
                self.add_error("contact_name", "Please enter your name.")
            # An email code is not enough for an attendant: they must show a
            # document from the hospital that an admin reviews.
            proof_type = cleaned_data.get("proof_type")
            if not proof_type:
                if "proof_type" not in self.errors:
                    self.add_error("proof_type", "Please choose a hospital document type.")
            elif proof_type not in ATTENDANT_PROOF_TYPES:
                self.add_error(
                    "proof_type",
                    "Patient attendants must upload a hospital document: "
                    "admission slip, doctor's blood slip or hospital request letter.",
                )
        elif requester_type and not cleaned_data.get("proof_type"):
            if "proof_type" not in self.errors:
                self.add_error("proof_type", "Please choose a proof document type.")

        password = cleaned_data.get("password")

        confirm_password = cleaned_data.get(
            "confirm_password"
        )

        if (
            password
            and confirm_password
            and password != confirm_password
        ):

            self.add_error(
                "confirm_password",
                "Passwords do not match."
            )
        elif password:
            _validate_new_password(password, "password", self)

        return cleaned_data



class RequesterNeedForm(SafeFormMixin, forms.ModelForm):
    class Meta:
        model = RequesterNeed
        fields = ['required_blood_group', 'required_units', 'date_and_time', 'urgency', 'patient_name']
        widgets = {
            'date_and_time': forms.DateTimeInput(attrs={'type': 'datetime-local'}),
            'required_units': forms.NumberInput(attrs={'min': 1}),
        }
        help_texts = {
            'urgency': (
                'Critical alerts the most donors at once and adds more every few minutes. '
                'Urgent alerts a larger group first. Normal alerts the best few and widens slowly.'
            ),
        }


class LoginForm(SafeFormMixin, forms.Form):
    ROLE_CHOICES = (
        ('donor', 'Donor'),
        ('requester', 'Requester'),
    )

    role = forms.ChoiceField(
        label='I am a',
        choices=ROLE_CHOICES,
        widget=forms.RadioSelect,
        initial='donor',
    )

    email = forms.CharField(
        label='Email or phone',
        widget=forms.TextInput(
            attrs={
                'placeholder': 'Email used at registration',
                'autocomplete': 'username',
            }
        ),
    )

    password = forms.CharField(
        label='Password',
        widget=forms.PasswordInput(
            attrs={
                'placeholder': 'Your password',
                'autocomplete': 'current-password',
            }
        ),
    )


class ForgotPasswordForm(SafeFormMixin, forms.Form):
    role = forms.ChoiceField(
        label='I am a',
        choices=LoginForm.ROLE_CHOICES,
        widget=forms.RadioSelect,
        initial='donor',
    )
    email = forms.EmailField(
        label='Email',
        widget=forms.EmailInput(attrs={'placeholder': 'Email used at registration'}),
    )


class SetNewPasswordForm(SafeFormMixin, forms.Form):
    password = forms.CharField(
        label='New password',
        min_length=8,
        widget=forms.PasswordInput(attrs={'placeholder': 'Choose a new password'}),
    )
    confirm_password = forms.CharField(
        label='Confirm new password',
        widget=forms.PasswordInput(attrs={'placeholder': 'Re-enter your new password'}),
    )

    def clean(self):
        cleaned_data = super().clean()
        password = cleaned_data.get('password')
        confirm_password = cleaned_data.get('confirm_password')

        if password and confirm_password and password != confirm_password:
            self.add_error('confirm_password', 'Passwords do not match.')
        elif password:
            _validate_new_password(password, 'password', self)

        return cleaned_data
