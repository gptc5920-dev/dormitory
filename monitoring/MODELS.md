# Detection model provenance

Run `python manage.py install_detection_models` to install the pinned checkpoints
in `backend/models`. `--check` verifies their SHA-256 digests without downloading.
Existing files with different content are left unchanged. HTTP detection requests
do not download checkpoints. Missing or failing models are reported in Detection details.

| File | Upstream | License |
| --- | --- | --- |
| `yolo11n.pt` | [Ultralytics YOLO11](https://docs.ultralytics.com/models/yolo11/), assets release `v8.4.0` | AGPL-3.0; Ultralytics enterprise terms are also available |
| `yolo11n-pose.pt` | [Ultralytics YOLO11 pose](https://docs.ultralytics.com/tasks/pose/), assets release `v8.4.0` | AGPL-3.0; Ultralytics enterprise terms are also available |
| `fire-smoke-yolov8n.pt` | [luminous0219/fire-and-smoke-detection-yolov8](https://github.com/luminous0219/fire-and-smoke-detection-yolov8), commit `c30923f568d915a53fcf85989be9fe5d4e030518`, `weights/best.pt` | [AGPL-3.0](https://github.com/luminous0219/fire-and-smoke-detection-yolov8/blob/c30923f568d915a53fcf85989be9fe5d4e030518/LICENSE) |

The smoke/fire checkpoint is a third-party YOLOv8n trained for 150 epochs on the
author's linked Roboflow dataset. This project did not train it. Upstream metrics
do not establish accuracy on dormitory cameras. Validate with representative
local footage, including gray walls, steam, lighting changes and small smoke.
Smoke/fire outputs remain possible events for manager review.

The object and hazard models run independently so installing a smoke-only model
does not remove bottle support. Gray-color smoke heuristics have been removed.
Legacy fire-color cues are disabled unless `ENABLE_FIRE_VISUAL_CUES=1`.

`possible_drinking` is a geometry rule using bottle detections and COCO pose
keypoints. It requires a visible nose and shoulders, a bottle close to the estimated
mouth, and a raised wrist near both. It is not a trained alcohol classifier or a
calibrated probability. Smoke and drinking incidents require matching detections
in two consecutive scans by default, isolated by camera/room or uploaded video.
An empty scan, a different region, or a gap over 15 seconds restarts confirmation.
Database state shares confirmation evidence across application workers.

No image-only detector here identifies the bottle's contents. Staff must inspect
the evidence and verify incidents before assigning them to a tenant.
