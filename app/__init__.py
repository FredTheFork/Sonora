from flask import Flask
from sqlalchemy import text
from config import Config
from app.extensions import db, login_manager  # Import FROM extensions


def ensure_schema_updates():
    """Add any new columns to an existing SQLite database without wiping data.

    SQLAlchemy's db.create_all() creates new tables (like friendships and
    friday_prizes) but does not alter tables that already exist in
    instance/sonora.db. SQLite also rejects `ALTER TABLE ... ADD COLUMN ... UNIQUE`,
    so the unique index on users.username is added separately.
    """
    if db.engine.dialect.name != 'sqlite':
        return

    with db.engine.begin() as conn:
        user_cols = {
            row[1] for row in conn.execute(text("PRAGMA table_info(users)")).fetchall()
        }
        if 'username' not in user_cols:
            conn.execute(text("ALTER TABLE users ADD COLUMN username VARCHAR(40)"))
        if 'bio' not in user_cols:
            conn.execute(text("ALTER TABLE users ADD COLUMN bio VARCHAR(200) DEFAULT ''"))
        if 'favorite_artist' not in user_cols:
            conn.execute(text("ALTER TABLE users ADD COLUMN favorite_artist VARCHAR(100) DEFAULT ''"))
        if 'is_public' not in user_cols:
            conn.execute(text("ALTER TABLE users ADD COLUMN is_public BOOLEAN NOT NULL DEFAULT 1"))

        conn.execute(
            text("CREATE UNIQUE INDEX IF NOT EXISTS ix_users_username ON users (username)")
        )

        inv_cols = {
            row[1] for row in conn.execute(text("PRAGMA table_info(user_inventory)")).fetchall()
        }
        if 'is_permanent_legendary' not in inv_cols:
            conn.execute(
                text(
                    "ALTER TABLE user_inventory ADD COLUMN is_permanent_legendary BOOLEAN NOT NULL DEFAULT 0"
                )
            )


def create_app():
    app = Flask(__name__)
    app.config.from_object(Config)

    db.init_app(app)
    login_manager.init_app(app)

    # Register Blueprints
    from app.routes.auth import auth_bp
    from app.routes.pool import pool_bp
    from app.routes.vault import vault_bp
    from app.routes.trade import trade_bp
    from app.routes.leaderboard import leaderboard_bp
    from app.routes.friends import friends_bp
    from app.routes.profile import profile_bp
    from app.routes.main import main_bp

    app.register_blueprint(main_bp)
    app.register_blueprint(auth_bp)
    app.register_blueprint(pool_bp)
    app.register_blueprint(leaderboard_bp)
    app.register_blueprint(vault_bp)
    app.register_blueprint(trade_bp)
    app.register_blueprint(friends_bp)
    app.register_blueprint(profile_bp)

    with app.app_context():
        from app import models
        db.create_all()
        ensure_schema_updates()

    return app
