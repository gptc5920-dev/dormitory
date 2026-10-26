# Face inference fixture

`face.jpg` is OpenCV's sample `lena.jpg`, downloaded from:
https://raw.githubusercontent.com/opencv/opencv/master/samples/data/lena.jpg

It exercises the bundled YuNet and SFace ONNX models without network access,
including resized-photo enrollment and matching. It is test data only and is
never seeded into the application database.
