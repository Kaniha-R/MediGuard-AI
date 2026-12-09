import os

from flask import Flask, abort, render_template, request

from app.config import Config
from app.extensions import db
from app.security import current_demo_user, generate_csrf_token, verify_csrf_token


def create_app(config_class=Config):
    app = Flask(__name__)
    app.config.from_object(config_class)

    db.init_app(app)

    # Register blueprints
    from app.routes.api import api_bp
    from app.routes.intelligence import intelligence_bp
    from app.routes.inventory import inventory_bp
    from app.routes.main import main_bp

    app.register_blueprint(main_bp)
    app.register_blueprint(inventory_bp)
    app.register_blueprint(intelligence_bp)
    app.register_blueprint(api_bp)

    @app.before_request
    def _csrf_protect():
        if request.method in ("POST", "PUT", "PATCH", "DELETE"):
            if not verify_csrf_token():
                abort(403)

    @app.context_processor
    def _inject_globals():
        return {
            "csrf_token": generate_csrf_token,
            "demo_user": current_demo_user(),
            "gemini_configured": bool(
                app.config.get("GEMINI_API_KEY") or os.environ.get("GEMINI_API_KEY", "").strip()
            ),
        }

    @app.errorhandler(403)
    def forbidden(_err):
        return render_template("errors/403.html"), 403

    @app.errorhandler(404)
    def not_found(_err):
        return render_template("errors/404.html"), 404

    @app.errorhandler(500)
    def internal_error(_err):
        db.session.rollback()
        return render_template("errors/500.html"), 500

    with app.app_context():
        db.create_all()
        if not app.config.get("TESTING", False):
            from app.services.seed import seed_database

            seed_database(reset=False, actor="Auto-Init Seeder")

    return app
