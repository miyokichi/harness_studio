"""Runtime fingerprints used to guard checkpoint continuation and replay."""

import hashlib
from importlib.resources import files


PACKAGE = files(__package__)
RUNTIME_FILES = ("kernel.py", "domain.py", "adapters.py", "store.py", "agent/workspace.py",
                 "agent/graphs.py", "agent/effects.py", "agent/backend.py", "agent/llm.py", "agent/messages.py",
                 "agent/config.py", "agent/profiles.py", "agent/factory.py", "agent/runtime.py",
                 "chat_types.py", "python_nodes.py", "components.py",
                 "json_schema.py", "model_config.py", "lean/Contracts.lean")
CARD_FILES = tuple(file for folder in (PACKAGE.joinpath("cards"), PACKAGE.joinpath("cards", "agent"))
                   for file in sorted(folder.iterdir(), key=lambda item: item.name) if file.name.endswith(".py"))
BUILD = hashlib.sha256(b"".join(file.read_bytes() for file in
    [*(PACKAGE.joinpath(name) for name in RUNTIME_FILES), *CARD_FILES])).hexdigest()

# These builds share the legacy graph operations and checkpoint format.
COMPATIBLE_PREDECESSORS = {
    "4023465d756451995b99a0d3ebc2e9b5ec8d71b53475d5ac18435a4fff64a947": (
        "47c54f70554709b607e120933c3e8170602724f970b6b280b259e4e2219644c3",
        "09c8dd40c464afdba5aa71e951d868fb074e69434b19b9cb6cb6868a8b12bbe3",
        "1a1e207e1dbf26a4f520d476a49d84a6a503fcf332e9a89616dcef663980d73a",
    ),
}
COMPATIBLE_BUILDS = (BUILD, *COMPATIBLE_PREDECESSORS.get(BUILD, ()))
