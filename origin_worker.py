"""Run the local Origin MCP server against one dedicated Origin instance."""


def main():
    import OriginExt
    import originpro
    from originpro.config import oext, po

    if not oext:
        raise RuntimeError("A standalone OriginExt connection is required.")

    def attach():
        # This process owns its COM application. The regular MCP attach would
        # select an existing desktop instance through ApplicationSI.
        if po._app is None:
            po._app = OriginExt.Application()
            po._app.LT_execute("sec -poc")

    originpro.attach = attach
    from originlab_mcp.server import main as serve

    serve()


if __name__ == "__main__":
    main()
