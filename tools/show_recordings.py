import pickle


try:
    with open("data/recordings.bin", "rb") as f:
        rec = pickle.load(f)
        print(rec)
except Exception as exc:
    print(exc)
