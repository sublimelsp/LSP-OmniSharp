from __future__ import annotations

from typing import TYPE_CHECKING
import os
import re
import shutil

import sublime

if TYPE_CHECKING:
    from typing import Any

from LSP.plugin import command_handler
from LSP.plugin import LspPlugin
from LSP.plugin import notification_handler
from LSP.plugin import OnPreStartContext
from LSP.plugin import Promise
from LSP.plugin import range_to_region
from lsp_utils import download_and_extract_github_asset
from lsp_utils import InstallDirectory
from lsp_utils import PlatformAssets
from lsp_utils import select_platform_asset

VERSION = "1.40.0"
REPOSITORY = "OmniSharp/omnisharp-roslyn"
ASSETS: PlatformAssets = {
    "linux-arm64": "omnisharp-linux-arm64-net10.0.zip",
    "linux-x32": "omnisharp-linux-x86.zip",
    "linux-x64": "omnisharp-linux-x64-net10.0.zip",
    "osx-arm64": "omnisharp-osx-arm64-net10.0.zip",
    "osx-x64": "omnisharp-osx-x64-net10.0.zip",
    "windows-arm64": "omnisharp-win-arm64-net10.0.zip",
    "windows-x32": "omnisharp-win-x86-net10.0.zip",
    "windows-x64": "omnisharp-win-x64-net10.0.zip",
}
BINARY = "OmniSharp.exe" if sublime.platform() == "windows" else "OmniSharp"


def _dotnet_root() -> str | None:
    # The server's executable only looks for .NET in DOTNET_ROOT and the default install location, so point it to the
    # dotnet on the PATH, which can be installed elsewhere, e.g. in ~/.dotnet by the install script.
    if os.environ.get("DOTNET_ROOT"):
        return None
    dotnet = shutil.which("dotnet")
    return os.path.dirname(os.path.realpath(dotnet)) if dotnet else None


class OmniSharp(LspPlugin):
    @classmethod
    def on_pre_start_async(cls, context: OnPreStartContext) -> None:
        asset = select_platform_asset(ASSETS)
        install_dir = InstallDirectory(cls.plugin_storage_path, "server", VERSION, asset)
        server_dir = install_dir.install(
            lambda path: download_and_extract_github_asset(
                REPOSITORY, f"v{VERSION}", asset, path, executables=[BINARY]
            )
        )
        cls.remove_legacy_installation()
        context.variables.update({
            'host_pid': str(os.getpid()),
            'server_binary_path': str(server_dir / BINARY),
        })
        if dotnet_root := _dotnet_root():
            context.configuration.env.setdefault("DOTNET_ROOT", dotnet_root)

    @classmethod
    def remove_legacy_installation(cls) -> None:
        """Remove the server that previous releases extracted directly into the package storage."""
        storage_path = cls.plugin_storage_path
        version_file = storage_path / "VERSION"
        if not version_file.is_file():
            return
        install_dir_pattern = re.compile(r"server-[0-9a-f]{8}")
        removed_all = True
        for path in storage_path.iterdir():
            if path == version_file or install_dir_pattern.fullmatch(path.name):
                continue
            try:
                if path.is_dir():
                    shutil.rmtree(path)
                else:
                    path.unlink()
            except OSError:
                removed_all = False
        # The VERSION file goes last, so that files still locked by a running server (on Windows) are retried on the
        # next start.
        if removed_all:
            version_file.unlink()

    # -- commands from the server that should be handled client-side ----------

    @command_handler("omnisharp/client/findReferences")
    def on_find_references(self, arguments: list[Any] | None) -> Promise[None]:
        if arguments:
            self._handle_quick_references(arguments)
        return Promise.resolve(None)

    def _handle_quick_references(self, arguments: list[Any]) -> None:
        session = self.weaksession()
        if not session:
            return
        sb = session.get_session_buffer_for_uri_async(arguments[0]["uri"])
        if not sb:
            return
        for sv in sb.session_views:
            if not sv.view.is_valid():
                continue
            region = range_to_region(sv.view, arguments[0]["range"])
            args = {"point": region.a}
            sv.view.run_command("lsp_symbol_references", args)
            return

    # --- custom notification handlers ----------------------------------------

    def _print(self, sticky: bool, fmt: str, *args: Any) -> None:
        session = self.weaksession()
        if session:
            message = fmt.format(*args)
            if sticky:
                session.set_config_status_async(message)
            else:
                session.set_config_status_async("")
                session.window.status_message(message)

    @notification_handler("o#/msbuildprojectdiagnostics")
    def on_msbuildprojectdiagnostics(self, params: Any) -> None:
        self._print(True, "Compiled {}", params["FileName"])

    @notification_handler("o#/projectconfiguration")
    def on_projectconfiguration(self, params: Any) -> None:
        self._print(False, "Project configured")

    @notification_handler("o#/unresolveddependencies")
    def on_unresolveddependencies(self, params: Any) -> None:
        self._print(False, "{} has unresolved dependencies", params["FileName"])

    def _get_assembly_name(self, params: Any) -> str | None:
        project = params.get("MsBuildProject")
        if project:
            assembly_name = project.get("AssemblyName")
            if isinstance(assembly_name, str):
                return assembly_name
        return None

    @notification_handler("o#/projectadded")
    def on_projectadded(self, params: Any) -> None:
        assembly_name = self._get_assembly_name(params)
        if assembly_name:
            self._print(False, "Project added: {}", assembly_name)

    @notification_handler("o#/projectchanged")
    def on_projectchanged(self, params: Any) -> None:
        assembly_name = self._get_assembly_name(params)
        if assembly_name:
            self._print(False, "Project changed: {}", assembly_name)


def plugin_loaded() -> None:
    OmniSharp.register()


def plugin_unloaded() -> None:
    OmniSharp.unregister()
