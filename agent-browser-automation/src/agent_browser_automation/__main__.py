import argparse

from .mcp.server import ServerProfile, create_server


def main() -> None:
    parser = argparse.ArgumentParser(description="Run an agent-browser-automation MCP profile.")
    parser.add_argument(
        "--profile",
        choices=[item.value for item in ServerProfile],
        default=ServerProfile.AGENT.value,
        help="MCP tool surface to expose; defaults to the single agent profile.",
    )
    arguments = parser.parse_args()
    create_server(profile=ServerProfile(arguments.profile)).run(transport="stdio")


if __name__ == "__main__":
    main()
