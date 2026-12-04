from fastapi import FastAPI

app = FastAPI(title="Resume Tailor API")


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}
