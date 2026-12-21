from django.contrib.auth.models import AbstractUser


class User(AbstractUser):
    """Own user model from the start, because it cannot be swapped in later. There is no public sign-up."""

    class Meta:
        db_table = "user"
