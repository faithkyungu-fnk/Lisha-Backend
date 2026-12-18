import re
from getpass import getpass

import click
from sqlalchemy import select
from sqlalchemy.engine import make_url
from sqlalchemy.exc import IntegrityError

from app.extensions import db
from app.models import User

EMAIL_PATTERN = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def register_cli(app):
    @app.cli.command("create-admin")
    def create_admin():
        """Create the initial administrator account securely."""
        database_url = make_url(app.config["SQLALCHEMY_DATABASE_URI"])

        click.echo("\nAdministrator account bootstrap")
        click.echo(f"Database: {database_url.database}")
        click.echo(f"Host: {database_url.host or 'local socket'}")

        if not click.confirm(
            "Are you certain this is the database you intend to modify?",
            default=False,
        ):
            raise click.Abort()

        existing_admin = db.session.execute(
            select(User.id).where(User.role == "admin").limit(1)
        ).scalar_one_or_none()

        if existing_admin is not None:
            raise click.ClickException(
                "An administrator already exists. Refusing to create another."
            )

        full_name = click.prompt("Administrator full name").strip()
        if not full_name or len(full_name) > 150:
            raise click.ClickException(
                "Full name must be between 1 and 150 characters."
            )

        email = click.prompt("Administrator email").strip().lower()
        if len(email) > 254 or not EMAIL_PATTERN.fullmatch(email):
            raise click.ClickException("Enter a valid email address.")

        password = getpass("Password (12–128 characters): ")
        confirmation = getpass("Confirm password: ")

        if not 12 <= len(password) <= 128:
            raise click.ClickException(
                "Password must be between 12 and 128 characters."
            )

        if password != confirmation:
            raise click.ClickException("Passwords do not match.")

        user = User(
            full_name=full_name,
            email=email,
            role="admin",
            is_active=True,
        )
        user.set_password(password)

        try:
            db.session.add(user)
            db.session.commit()
        except IntegrityError:
            db.session.rollback()
            raise click.ClickException(
                "Could not create administrator. The email may already be registered."
            ) from None

        click.echo(
            f"Administrator account created successfully (user ID: {user.id})."
        )
