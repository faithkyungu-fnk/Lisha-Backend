import logging
import re
from logging.config import fileConfig

from alembic import context
from flask import current_app

config = context.config

fileConfig(config.config_file_name)
logger = logging.getLogger("alembic.env")


def get_engine():
    try:
        return current_app.extensions["migrate"].db.get_engine()
    except (TypeError, AttributeError):
        return current_app.extensions["migrate"].db.engine


def get_engine_url():
    try:
        return get_engine().url.render_as_string(
            hide_password=False,
        ).replace("%", "%%")
    except AttributeError:
        return str(get_engine().url).replace("%", "%%")


target_db = current_app.extensions["migrate"].db
config.set_main_option("sqlalchemy.url", get_engine_url())


def get_metadata():
    if hasattr(target_db, "metadatas"):
        return target_db.metadatas[None]

    return target_db.metadata


def normalize_index_expression(expression):
    """Normalize equivalent PostgreSQL and SQLAlchemy trim expressions."""
    expression = str(expression).lower()

    expression = re.sub(
        r"\btrim\s*\(\s*both\s+from\s+",
        "trim(",
        expression,
    )

    return re.sub(r"\s+", "", expression)


def include_object(
    obj,
    name,
    type_,
    reflected,
    compare_to,
):
    """Ignore only the known equivalent SKU index expression difference."""
    if (
        type_ == "index"
        and name == "uq_product_variants_sku_normalized"
        and compare_to is not None
    ):
        current_expressions = getattr(obj, "expressions", ())
        other_expressions = getattr(compare_to, "expressions", ())

        if (
            len(current_expressions) == 1
            and len(other_expressions) == 1
            and obj.unique == compare_to.unique
            and normalize_index_expression(current_expressions[0])
            == normalize_index_expression(other_expressions[0])
        ):
            return False

    return True


def run_migrations_offline():
    url = config.get_main_option("sqlalchemy.url")

    context.configure(
        url=url,
        target_metadata=get_metadata(),
        literal_binds=True,
    )

    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online():
    def process_revision_directives(
        migration_context,
        revision,
        directives,
    ):
        if getattr(config.cmd_opts, "autogenerate", False):
            script = directives[0]

            if script.upgrade_ops.is_empty():
                directives[:] = []
                logger.info("No changes in schema detected.")

    conf_args = current_app.extensions["migrate"].configure_args

    if conf_args.get("process_revision_directives") is None:
        conf_args["process_revision_directives"] = (
            process_revision_directives
        )

    existing_include_object = conf_args.get("include_object")

    def combined_include_object(
        obj,
        name,
        type_,
        reflected,
        compare_to,
    ):
        if not include_object(
            obj,
            name,
            type_,
            reflected,
            compare_to,
        ):
            return False

        if existing_include_object is not None:
            return existing_include_object(
                obj,
                name,
                type_,
                reflected,
                compare_to,
            )

        return True

    conf_args["include_object"] = combined_include_object

    connectable = get_engine()

    with connectable.connect() as connection:
        context.configure(
            connection=connection,
            target_metadata=get_metadata(),
            **conf_args,
        )

        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
