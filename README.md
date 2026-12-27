# AI-assisted CAS data validation

Measures the buttons, labels, display and lights of a flat control panel from an IGES file, and writes a report and a CSV. An offline AI reads the labels and turns plain requests into changed settings. It never supplies a measured number.

Website: https://ashutoshrane.github.io/hmi-panel-measure/

## Set up

1. Install Python 3.12 or later and SolidCraft, with `solidcraft-cli` on the PATH.
2. Unpack [Ollama for Windows](https://github.com/ollama/ollama/releases) into a folder named `ollama` next to `start_ai.bat`, and run `start_ai.bat`.
3. In a second window, download the model once (6.2 GB): `ollama\ollama.exe pull qwen3-vl:8b`

After that no internet is needed. `start_ai.bat` keeps the AI on this PC and turns Ollama's cloud features off.

## Use

Drag an `.igs` file onto `Drop CAD file here.bat`, or:

```
python -I analyse.py panel.igs results
python -I assistant.py panel.igs results/config.json results
```

`analyse.py` looks at the model, finds the front, the panel, the buttons, the display and the lights, and shows you a picture. Press Enter if it is right, or say what is wrong. Then it measures. `assistant.py` answers questions and changes limits, labels, notes and report columns.

`cas_measure.py panel.igs config.json results` skips the AI's look and uses the part names in `config.json`. Your own limits also go in `config.json`.

What happens inside, with pictures and test results: https://ashutoshrane.github.io/hmi-panel-measure/process.html

## Not covered

- Only one model, the sample steering wheel, has been tested.
- A panel and buttons that are one single body cannot be told apart. Files with only loose surfaces have not been tested.
- CATIA exports have not been tested. The sample came from Creo.
- Icons on curved or tilted surfaces, printed icons, and icons drawn only as curves are not found.
- `test_offline_ai.py` is written for the sample panel.
- The limits in `config.json` are examples from a public FAA document. Replace them with your own.

The sample model is the [Formula Renault 2.0 steering wheel](https://grabcad.com/library/formula-renault-2-0-steering-wheel-and-quick-release-system-1) by Juan Remón on GrabCAD. The CAD file is not included; download it there.
