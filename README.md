# HMI panel measurement

Measures the buttons, labels, display and lights of a flat control panel from an IGES file, and writes a report and a CSV. An offline AI reads the labels and turns plain requests into changed settings. It never supplies a measured number.

Website: https://ashutoshrane.github.io/hmi-panel-measure/

## Set up

1. Install Python 3.12 or later and SolidCraft, with `solidcraft-cli` on the PATH.
2. Unpack [Ollama for Windows](https://github.com/ollama/ollama/releases) into a folder named `ollama` next to `start_ai.bat`, and run `start_ai.bat`.
3. In a second window, download the model once (6.2 GB): `ollama\ollama.exe pull qwen3-vl:8b`

After that no internet is needed. `start_ai.bat` keeps the AI on this PC and turns Ollama's cloud features off.

## Use

```
python -I cas_measure.py panel.igs config.json results
python -I assistant.py panel.igs config.json results
```

For a new panel, first set the part names, viewing direction and limits in `config.json`, and clear `icon_names` so the AI reads the labels. If the part names do not match, the script lists the names in the file and suggests which is which. Check that suggestion: in testing it was only partly right.

## Not covered

- CATIA exports have not been tested. The sample came from Creo.
- Icons on curved or tilted surfaces, printed icons, and icons drawn only as curves are not found.
- `validate.py` and `test_offline_ai.py` are written for the sample panel, and the second check may need changes for another one.
- The limits in `config.json` are examples from a public FAA document. Replace them with your own.

The sample model is the [Formula Renault 2.0 steering wheel](https://grabcad.com/library/formula-renault-2-0-steering-wheel-and-quick-release-system-1) by Juan Remón on GrabCAD. The CAD file is not included; download it there.
