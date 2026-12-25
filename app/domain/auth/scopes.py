from enum import StrEnum


class Scope(StrEnum):
    DECKS_READ = "decks:read"
    DECKS_WRITE = "decks:write"
    NOTES_READ = "notes:read"
    NOTES_WRITE = "notes:write"
    STUDY_WRITE = "study:write"
    MEDIA_READ = "media:read"
    MEDIA_WRITE = "media:write"


ALL_SCOPES = tuple(Scope)
