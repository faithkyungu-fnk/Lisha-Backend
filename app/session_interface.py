from flask_session.base import ServerSideSessionInterface
from flask_session.sqlalchemy.sqlalchemy import SqlAlchemySessionInterface

from app.models.server_session import ServerSession


class ReusableSqlAlchemySessionInterface(SqlAlchemySessionInterface):
    """SQLAlchemy session interface using the application's existing model."""

    def __init__(
        self,
        app,
        client,
        key_prefix="session:",
        use_signer=False,
        permanent=True,
        sid_length=32,
        serialization_format="msgpack",
        cleanup_n_requests=None,
    ):
        self.app = app
        self.client = client
        self.sql_session_model = ServerSession

        ServerSideSessionInterface.__init__(
            self,
            app=app,
            key_prefix=key_prefix,
            use_signer=use_signer,
            permanent=permanent,
            sid_length=sid_length,
            serialization_format=serialization_format,
            cleanup_n_requests=cleanup_n_requests,
        )
