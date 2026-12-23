"""Export the archived LoFi CNN as an explicitly experimental smoke-test model."""

from pathlib import Path

import onnx
import torch
from torch import nn


class Pool(nn.Module):
    def forward(self, x):
        h, w = 7, 7  # CNN output for a fixed 100 x 52 input.
        return torch.cat([torch.cat([
            x[:, :, i*h//2:((i+1)*h+1)//2, j*w//4:((j+1)*w+3)//4].mean((2, 3), keepdim=True)
            for j in range(4)], dim=3) for i in range(2)], dim=2)


class SmokeModel(nn.Module):
    def __init__(self, checkpoint):
        super().__init__()
        layers = []
        for a, b, stride in ((2, 16, (2, 1)), (16, 32, 2), (32, 48, 2), (48, 64, 2)):
            layers.extend([nn.Conv2d(a, b, 3, stride, 1, bias=False), nn.BatchNorm2d(b), nn.ReLU()])
        self.net = nn.Sequential(nn.Sequential(*layers, Pool(), nn.Flatten(), nn.Linear(512, 64)),
                                 nn.Linear(64, 64), nn.ReLU(), nn.Linear(64, 64), nn.ReLU(), nn.Linear(64, 2))
        self.net.load_state_dict(checkpoint["state_dict"])
        self.register_buffer("center", checkpoint["center"])
        self.register_buffer("scale", checkpoint["scale"])

    def forward(self, x):
        # Two phase pairs, one per board. Pad the five absent tones for shape only.
        x = torch.cat((x[:, 1:3], x[:, 4:6]), dim=0)
        x = torch.cat((x, x[..., -1:].expand(-1, -1, -1, 5)), dim=-1)
        residual = x - x.mean(dim=-2, keepdim=True)
        sd = (residual.square().sum(dim=-2, keepdim=True) / 99).sqrt()
        xy = self.net(residual / (sd + 1e-8)) * self.scale + self.center
        return xy.mean(dim=0, keepdim=True)


def main():
    root = Path(__file__).resolve().parent.parent
    path = root / ".local_archive/demo/output_realigned/tiny_fold0.pt"
    target = root / "models/lofi_smoke.onnx"
    torch.set_num_threads(2)
    model = SmokeModel(torch.load(path, map_location="cpu", weights_only=True)).eval()
    with torch.no_grad():
        sample = torch.randn(1, 6, 100, 47)
        features = torch.randn(2, 64, 7, 7)
        torch.testing.assert_close(Pool()(features), nn.functional.adaptive_avg_pool2d(features, (2, 4)))
        torch.onnx.export(model, sample, str(target), input_names=["csi"], output_names=["xy"],
                          opset_version=17, dynamo=False)
    program = onnx.load(target)
    onnx.helper.set_model_props(program, {"feature_version": "lltf47-2board-amp-phase-detrended-v1",
                                         "experimental": "lofi-smoke"})
    onnx.checker.check_model(program)
    onnx.save(program, target)
    print(target)


if __name__ == "__main__":
    main()
