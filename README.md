# The small AI of MargRaksha10

These files let the app understand which of its own commands a driver means, in
English, Hindi, Telugu, Tamil, Kannada, Marathi and Bengali, on the phone and
without internet. The app downloads them only when the driver asks for it.

`words.onnx` and `pieces.bin` are made from
[multilingual-e5-small](https://huggingface.co/intfloat/multilingual-e5-small)
by Liang Wang and others at Microsoft, under the MIT licence, with the words of
other scripts left out. `kinds.bin` was taught for this app from example
sentences.
