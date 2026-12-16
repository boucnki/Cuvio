# Validation CutDeck V0.4.8.0 — contrat graphique des sous-titres

Aucun changement visible : cette version prépare les données.

- `SubtitleTrackSettings` dans le projet : style partagé (`TitleStyle`),
  incrustation (désactivée par défaut), visibilité, verrouillage, position
  verticale, nombre de lignes, mode de minutage, 17 identifiants de style.
- `SubtitleWord` : la transcription Whisper garde les timings par mot ;
  édition des horaires, scission et fusion les conservent.
- Négociation `subtitle_track_v1` : exigée uniquement si des mots ou des
  réglages non par défaut existent.
- Anciens projets : relus avec l’incrustation désactivée, sous-titres
  ré-enregistrés à l’identique, aucune fonctionnalité nouvelle exigée.
- `set_subtitle_track_settings` : undo/redo, verrouillage respecté.
- Diagnostic : réglages de piste et nombre de mots dans le LISEZ-MOI.
- Référence des 17 styles (Typulse) : `docs/SOUS_TITRES_STYLES.md`.

Tests : 179 réussis (9 nouveaux dans `tests/test_subtitle_contract_v0480.py`).
