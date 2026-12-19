"""Development entry point for IntelliMarket AI."""

from app import create_app


def main() -> None:
    """Create the application and start Flask's development server."""
    app = create_app()
    if app.config.get("IS_PRODUCTION"):
        raise RuntimeError(
            "Do not use Flask's development server in production. "
            "Start with: waitress-serve --call run:create_app"
        )
    app.run(debug=app.config["DEBUG"])


if __name__ == "__main__":
    main()
