from fastapi import APIRouter

from app.api.v1 import auth, decks, health, note_types, notes, presets, study

router = APIRouter(prefix="/api/v1")
router.include_router(health.router)
router.include_router(auth.router)
router.include_router(auth.login_router)
router.include_router(presets.router)
router.include_router(decks.router)
router.include_router(note_types.router)
router.include_router(notes.router)
router.include_router(study.router)
