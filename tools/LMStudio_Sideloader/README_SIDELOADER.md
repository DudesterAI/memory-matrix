# LM Studio Streamlined Sideloader

## Purpose

This utility simplifies importing externally downloaded GGUF models into LM Studio without copying large model files into LM Studio's own storage folder.

The original GGUF remains wherever the user stores it, such as:

`D:\Models\Qwen3.8-27B\Qwen3.8-27B-Q8_0.gguf`

The sideloader asks LM Studio to import the model by symbolic link, then optionally creates the matching symbolic link for an `mmproj` vision projector.

## Files

- `SIDELOAD_MODEL.bat` — normal user launcher
- `sideload_model.ps1` — actual sideload logic
- `README_SIDELOADER.md` — this guide

## Requirements

- Windows
- LM Studio installed
- LM Studio launched at least once so the `lms` CLI is available
- Main model in GGUF format
- Optional `mmproj*.gguf` file for a vision-language model
- Administrator privileges may be required to create symbolic links depending on Windows configuration

## Normal Use

1. Place the main GGUF wherever you permanently want to store models.
2. If the model uses a vision projector, place the `mmproj*.gguf` in the same source folder.
3. Double-click:

`SIDELOAD_MODEL.bat`

4. Select the main `.gguf` when prompted.
5. Enter the model creator/publisher and display name.
6. If a matching `mmproj*.gguf` is found beside the model, choose whether to attach it.
7. The utility imports the main model into LM Studio by symbolic link.
8. If applicable, it creates a symbolic link for the projector beside the LM Studio model link.
9. It runs `lms ls` so the user can verify that LM Studio sees the model.

The source GGUF is not duplicated.

## Why Symbolic Links

A 20–40 GB GGUF does not need to be copied into LM Studio's default model directory.

Instead:

`LM Studio model entry -> symbolic link -> D:\Models\...actual model.gguf`

This keeps the model library organized in one permanent location and prevents duplicate storage.

## Vision Models

LM Studio recognizes a compatible vision projector when an `mmproj*.gguf` file is located beside the imported model inside LM Studio's model structure.

The sideloader therefore creates:

`LM Studio model folder\model.gguf -> original model`

and:

`LM Studio model folder\mmproj-....gguf -> original projector`

If the projector is recognized, LM Studio should expose image attachment/input controls when that model is loaded.

## Existing Models

The tool is intended primarily for new sideloads.

If LM Studio already contains a symbolic-link import of the same GGUF, the safest approach is to verify the existing entry in `lms ls` before re-importing.

## Advanced PowerShell Use

The underlying script can also be called directly:

```powershell
powershell.exe -ExecutionPolicy Bypass -File .\sideload_model.ps1 `
  -ModelPath "D:\Models\Model\model.gguf" `
  -MmprojPath "D:\Models\Model\mmproj-model.gguf" `
  -Publisher "Qwen" `
  -ModelName "Qwen3.8-27B-Q8_0"
```

The batch launcher is recommended for normal use.

## Troubleshooting

### `lms` not found

Launch LM Studio once, close and reopen the command environment, then rerun the sideloader.

### Symbolic-link permission error

Run `SIDELOAD_MODEL.bat` as Administrator, or enable Windows Developer Mode if appropriate for the machine.

### Model imports but will not load

This usually indicates a runtime/architecture issue rather than a sideload problem.

Open LM Studio's runtime manager and update the appropriate llama.cpp CUDA/CPU/Vulkan runtime.

### Vision button does not appear

Confirm:

- the selected model is actually a vision-language model
- the correct `mmproj` file was supplied
- the projector symbolic link is in the same LM Studio model directory as the main GGUF link
- the current LM Studio runtime supports that model architecture

## Air-Gapped Use

The sideloader itself requires no Internet access.

All required GGUF/model/projector files must already be present on the machine. LM Studio and an appropriate inference runtime must also already be installed.

## Intended Deliverables Layout

A convenient archive layout is:

```text
Deliverables\
    MemoryMatrix_ZIP_Installer_Option.zip
    MemoryMatrix_Single_File_EXE_Builder.zip
    README_NEW_USER.md
    LMStudio_Sideloader\
        SIDELOAD_MODEL.bat
        sideload_model.ps1
        README_SIDELOADER.md
```

The sideloader is intentionally separate from Memory Matrix because model management and cross-thread memory are independent utilities.
