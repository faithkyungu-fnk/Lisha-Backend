from app.extensions import db
from app.models import User


def test_create_admin_creates_hashed_password(app, monkeypatch):
    from app import cli

    passwords = iter(["StrongAdminPassword123!", "StrongAdminPassword123!"])
    monkeypatch.setattr(cli, "getpass", lambda _: next(passwords))

    result = app.test_cli_runner().invoke(
        args=["create-admin"],
        input="y\nLisha Administrator\nadmin@example.com\n",
    )

    assert result.exit_code == 0, result.output
    assert "Administrator account created successfully" in result.output

    with app.app_context():
        admin = db.session.execute(
            db.select(User).where(User.email == "admin@example.com")
        ).scalar_one()

        assert admin.role == "admin"
        assert admin.is_active is True
        assert admin.password_hash != "StrongAdminPassword123!"
        assert admin.check_password("StrongAdminPassword123!")


def test_create_admin_refuses_when_admin_already_exists(app):
    with app.app_context():
        existing_admin = User(
            full_name="Existing Administrator",
            email="existing-admin@example.com",
            role="admin",
        )
        existing_admin.set_password("ExistingAdminPassword123!")
        db.session.add(existing_admin)
        db.session.commit()

    result = app.test_cli_runner().invoke(
        args=["create-admin"],
        input="y\n",
    )

    assert result.exit_code != 0
    assert "An administrator already exists" in result.output

    with app.app_context():
        admins = db.session.execute(
            db.select(User).where(User.role == "admin")
        ).scalars().all()

        assert len(admins) == 1


def test_create_admin_rejects_short_password(app, monkeypatch):
    from app import cli

    passwords = iter(["short", "short"])
    monkeypatch.setattr(cli, "getpass", lambda _: next(passwords))

    result = app.test_cli_runner().invoke(
        args=["create-admin"],
        input="y\nLisha Administrator\nadmin@example.com\n",
    )

    assert result.exit_code != 0
    assert "Password must be between 12 and 128 characters" in result.output

    with app.app_context():
        admin_count = db.session.execute(
            db.select(db.func.count()).select_from(User).where(
                User.role == "admin"
            )
        ).scalar_one()

        assert admin_count == 0


def test_create_admin_aborts_without_database_confirmation(app):
    result = app.test_cli_runner().invoke(
        args=["create-admin"],
        input="n\n",
    )

    assert result.exit_code != 0
    assert "Aborted" in result.output

    with app.app_context():
        admin_count = db.session.execute(
            db.select(db.func.count()).select_from(User).where(
                User.role == "admin"
            )
        ).scalar_one()

        assert admin_count == 0
