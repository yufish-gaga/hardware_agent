"""Development server entry point."""

import uvicorn


def main() -> None:
    uvicorn.run(
        "robolog_sentinel_control_api.app:app",
        host="0.0.0.0",
        port=8000,
    )


if __name__ == "__main__":
    main()
