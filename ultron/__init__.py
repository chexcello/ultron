"""ultron application factory."""

import os

from flask import Flask, jsonify, render_template, request

from .constants import APP_VERSION, DEFAULT_SETTINGS
from .db import init_app as init_db_app
from .db import init_db
from .helpers import register_helpers


def create_app(test_config=None):
    app = Flask(__name__, instance_relative_config=True)

    app.config.from_mapping(
        SECRET_KEY=os.environ.get("ULTRON_SECRET_KEY", "ultron-local-development-key"),
        DATABASE=os.path.join(app.instance_path, "ultron.db"),
        MAX_CONTENT_LENGTH=16 * 1024 * 1024,
        APP_VERSION=APP_VERSION,
        DEFAULT_SETTINGS=DEFAULT_SETTINGS,
    )

    if test_config:
        app.config.update(test_config)
    # faster-whisper models live here, apart from Ollama's chat/OCR/vision models.
    app.config.setdefault(
        "AUDIO_MODELS_DIR",
        os.environ.get("ULTRON_AUDIO_MODELS_DIR") or os.path.join(app.instance_path, "models", "audio"),
    )
    app.config.setdefault(
        "IMAGE_MODELS_DIR",
        os.environ.get("ULTRON_IMAGE_MODELS_DIR") or os.path.join(app.instance_path, "models", "image"),
    )
    # Generated images are kept here until the user deletes them.
    app.config.setdefault(
        "GENERATED_IMAGES_DIR",
        os.environ.get("ULTRON_IMAGES_DIR") or os.path.join(app.instance_path, "images"),
    )
    # sd-cli installed by scripts/install-engines.sh, in its own subfolder
    # (instance/engines/stable-diffusion.cpp).
    app.config.setdefault(
        "ENGINES_DIR",
        os.environ.get("ULTRON_ENGINES_DIR") or os.path.join(app.instance_path, "engines"),
    )
    from .services import engines

    engines.configure(app.config["ENGINES_DIR"])

    os.makedirs(app.instance_path, exist_ok=True)

    init_db_app(app)
    register_helpers(app)

    from .blueprints.audio import bp as audio_bp
    from .blueprints.calendar import bp as calendar_bp
    from .blueprints.chat import bp as chat_bp
    from .blueprints.documents import bp as documents_bp
    from .blueprints.evolution import bp as evolution_bp
    from .blueprints.home import bp as home_bp
    from .blueprints.imagegen import bp as imagegen_bp
    from .blueprints.memory import bp as memory_bp
    from .blueprints.notes import bp as notes_bp
    from .blueprints.marketing import bp as marketing_bp
    from .blueprints.notifications import bp as notifications_bp
    from .blueprints.search import bp as search_bp
    from .blueprints.tasks_projects import bp as tasks_projects_bp
    from .blueprints.settings import bp as settings_bp
    from .blueprints.vision import bp as vision_bp

    for blueprint in (
        home_bp,
        marketing_bp,
        notifications_bp,
        search_bp,
        chat_bp,
        documents_bp,
        vision_bp,
        audio_bp,
        imagegen_bp,
        calendar_bp,
        tasks_projects_bp,
        evolution_bp,
        memory_bp,
        notes_bp,
        settings_bp,
    ):
        app.register_blueprint(blueprint)

    @app.errorhandler(404)
    def not_found(error):
        if request.path.startswith("/api/"):
            return jsonify(error="Not found."), 404
        return render_template("404.html", page="not-found", page_title="Not found"), 404

    @app.errorhandler(413)
    def too_large(error):
        if request.path.startswith("/api/"):
            return jsonify(error="The uploaded file is too large."), 413
        return render_template("500.html", page="error", page_title="Error"), 413

    @app.errorhandler(500)
    def server_error(error):
        if request.path.startswith("/api/"):
            return jsonify(error="Something went wrong on the local server."), 500
        return render_template("500.html", page="error", page_title="Error"), 500

    with app.app_context():
        init_db()

    # Periodic evolution analysis runs in its own thread and never in the chat path.
    from .services import evolution
    evolution.start_worker(app)
    from .services import task_scheduler
    task_scheduler.start_worker(app)

    return app
