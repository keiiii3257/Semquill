import json

from semquill.api.main import create_app


def main() -> None:
    app = create_app()
    schema = app.openapi()

    print(json.dumps(schema, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
