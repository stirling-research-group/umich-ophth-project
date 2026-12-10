"""Legacy DeepLabCut experiment. Supply an approved local video as the sole argument."""

import argparse
from pathlib import Path

import deeplabcut

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("video", type=Path)
video = parser.parse_args().video.resolve(strict=True)
models_dir = Path(__file__).resolve().parent / "models"

# Use the full_human model as the pretrained model for this initial baseline, it is part of DeepLabCut's pretrained models
deeplabcut.create_pretrained_project(
    project="ophtho-baseline-human",
    experimenter="station",
    videos=[str(video)],
    model="full_human",
    working_directory=str(models_dir),
    copy_videos=True,
    analyzevideo=False,
    createlabeledvideo=False,
    engine=deeplabcut.Engine.TF,
)