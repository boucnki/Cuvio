from __future__ import annotations

import json
from pathlib import Path
import shutil
import subprocess
import tempfile

from cuvio import __version__
from cuvio.core.models import Project
from cuvio.core.title_animation_catalog import TITLE_ANIMATION_CATALOG
from cuvio.engines.render_plan import TitleLayerInput, append_title_track_layers
from cuvio.engines.timeline_engine import TimelineEngine


def main() -> int:
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        raise SystemExit("FFmpeg est introuvable.")
    results: list[dict[str, object]] = []
    for definition in TITLE_ANIMATION_CATALOG[12:24]:
        directions = definition.directions or ("",)
        for direction in directions:
            project = Project()
            project.settings.width = 320
            project.settings.height = 180
            project.settings.fps_numerator = 25
            project.settings.fps_denominator = 1
            engine = TimelineEngine(project.timeline)
            title = engine.insert_title("Dynamique", 0, 1_000_000)
            parameters = {"direction": direction} if direction else {}
            engine.set_title_animation(
                title.id,
                definition.category,
                definition.effect_id,
                definition.default_duration_frames,
                parameters,
            )
            graph = ["[1:v:0]format=rgba[base]"]
            output, count = append_title_track_layers(
                graph,
                "base",
                project,
                track=None,
                output_width=320,
                output_height=180,
                fps="25/1",
                title_inputs={title.id: TitleLayerInput(0, 160, 90, 1.0)},
                namespace="dynamic_",
            )
            if count != 1:
                raise SystemExit(f"Graphe absent pour {definition.effect_id}.")
            with tempfile.TemporaryDirectory(prefix="cuvio-title-dynamic-") as directory:
                script = Path(directory) / "graph.txt"
                script.write_text(";".join(graph), encoding="utf-8")
                completed = subprocess.run(
                    [
                        ffmpeg,
                        "-hide_banner",
                        "-loglevel",
                        "error",
                        "-y",
                        "-f",
                        "lavfi",
                        "-i",
                        "color=c=white:s=160x90:r=25:d=0.04",
                        "-f",
                        "lavfi",
                        "-i",
                        "color=c=0x202020:s=320x180:r=25:d=1",
                        "-filter_complex_script",
                        str(script),
                        "-map",
                        f"[{output}]",
                        "-frames:v",
                        "25",
                        "-f",
                        "null",
                        "-",
                    ],
                    capture_output=True,
                    text=True,
                )
            if completed.returncode:
                suffix = f"/{direction}" if direction else ""
                raise SystemExit(
                    f"FFmpeg refuse {definition.effect_id}{suffix}: "
                    f"{completed.stderr.strip()}"
                )
            results.append(
                {
                    "id": definition.effect_id,
                    "category": definition.category,
                    "direction": direction or None,
                    "status": "PASS",
                }
            )
    print(
        json.dumps(
            {
                "version": __version__,
                "status": "PASS_DYNAMIC_TITLE_ANIMATION_PACK",
                "cases": results,
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
