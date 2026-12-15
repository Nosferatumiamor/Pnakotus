# TRACE-C — portabilité et ménage

Pipeline validé (juin 2026) : **SAM2 aplats** + LaMa encre résiduelle (`--tipex-mode mit`).

## Installation minimale (machine neuve)

```powershell
# 1. Venv racine
python -m venv .venv
.venv\Scripts\pip install -r requirements.txt

# 2. SAM 2.1 (obligatoire pour tipex mit/dots)
codecs\trace_c\setup_sam2.ps1

# 3. LaMa MIT (obligatoire pour encode mit — residual ink)
git clone https://github.com/zyddnys/manga-image-translator.git tools\manga-image-translator
scripts\setup_mit.ps1
# Premier LaMa : télécharge les poids dans tools\manga-image-translator\models\

# 4. OCR texte planches (extract JSON avant encode)
.venv\Scripts\pip install surya-ocr easyocr

# 5. Binaires (tools\manifest.yaml)
#    - realesrgan-ncnn-vulkan.exe  → decode upscale
#    - llama-server + gemma GGUF   → optionnel, VLM bulles
```

Vérifier : ` .venv\Scripts\python.exe codecs\trace_c\trace_c.py status`

## Où sont les modèles

| Composant | Emplacement attendu | Taille ~ |
|-----------|---------------------|----------|
| SAM2 small | `tools/sam2/checkpoints/sam2.1_hiera_small.pt` | ~180 Mo |
| SAM2 config | `tools/sam2/sam2/configs/sam2.1/sam2.1_hiera_s.yaml` | (repo) |
| LaMa (MIT) | `tools/manga-image-translator/models/` | ~200 Mo (1er run) |
| Gemma 4 VLM | `tools/vlm/gemma-4-e2b-it.gguf` + mmproj | ~4,4 Go |
| llama-server | `tools/llama.cpp/llama-server.exe` | binaire |
| Real-ESRGAN | `tools/realesrgan/realesrgan-ncnn-vulkan.exe` + `models/` | binaire + ~50 Mo |

Variables de repli : `SAM2_ROOT`, `SAM2_CHECKPOINT`, `SAM2_CONFIG`, `MIT_ROOT`, `MIT_PYTHON`.

## Ce qui est nécessaire au runtime (mit)

```
encode planche.jpg
  → trace_c_text (JSON zones)     # Surya + EasyOCR + VLM optionnel
  → sam2_tipex.clean_page         # SAM2 + patates couleur
  → mit_lama_runner (si encre résiduelle)
  → trace_i (TRACE-I proxy)
decode .cpnak
  → trace_i + realesrgan
  → text_overlay
```

**Pas besoin** : serveur MIT `:5003`, détection MIT auto, mode `pierce`.

## Fichiers codec — garder / optionnel / retirer

### Actifs (ne pas supprimer)

| Fichier | Rôle |
|---------|------|
| `trace_c.py` | CLI encode/decode |
| `sam2_tipex.py` | Gommage patates SAM2 |
| `sam2_bubble_mask.py` | Segmentation bulle + encre |
| `mit_inpaint.py`, `mit_lama_runner.py`, `mit_config_inpaint.json` | LaMa résiduel |
| `bubble_mask.py`, `bubble_analysis.py` | Aplats / détection fond plat |
| `trace_c_text.py`, `crop_utils.py`, `vlm_transcribe.py` | Extract texte |
| `ocr_test_surya.py` | **Lib** Surya (importé par trace_c_text) |
| `text_overlay.py` | Overlay decode |
| `tipex_dots.py` | Mode `--tipex-mode dots` |
| `setup_sam2.ps1` | Install SAM2 |

### Modes alternatifs (garder si CLI les expose)

| Fichier | Mode |
|---------|------|
| `pierce_compose.py` | `pierce` (expérimental, non défaut) |

### Candidats à suppression (code mort)

| Fichier | Raison |
|---------|--------|

Renommer `ocr_test_surya.py` → `surya_detect.py` serait plus clair (refactor ultérieur).

## Dossiers — quoi virer / garder

### À supprimer sans risque (artefacts de dev)

| Dossier | Contenu |
|---------|---------|
| `test/BD/002` … `007` | Itérations mit/dots/pierce/sam2 |
| `test/BD/003/ocr_test*` | Benchmarks OCR |
| `test/BD/003/decoded_glyphs*` | Prototypes glyphs |
| `test/BD/004/*` | Toutes les variantes decoded_mit/dots/pierce |
| `test/BD/006_sam2_rendu`, `007_sam2_flat` | Rendus intermédiaires |
| `data/work/trace_c/` | Scratch encode/decode (régénérable) |

### À garder comme référence

| Dossier | Raison |
|---------|--------|
| `test/BD/008_sam2_patch/` | Rendus validés (overlay + tipex) |
| `test/BD/003/text_extract/` | JSON texte des 3 planches test (ou regénérer via extract) |
| `test/BD/*.jpg` | Planches sources (si tu les gardes pour régression) |

### Outils — garder

| Dossier | TRACE-C |
|---------|---------|
| `tools/sam2/` | **Oui** (pip install -e) |
| `tools/manga-image-translator/` | **Oui** (LaMa subprocess) |
| `tools/realesrgan/` | **Oui** (decode) |
| `tools/vlm/`, `tools/llama.cpp/` | Optionnel (extract VLM) |

## Dépendances pip manquantes dans requirements.txt racine

À ajouter pour TRACE-C autonome (hors MIT/SAM2 install scripts) :

```
easyocr
surya-ocr
```

Le reste (torch, opencv, pillow, compressai, pymupdf, img2pdf) est déjà dans `requirements.txt`.

## TRACE-D × Gemma / SAM (pincettes)

**Aujourd’hui TRACE-D (scans)** : contours OpenCV → PaddleOCR (+ DocTR manuscrit) → blocs JSON.  
**TRACE-C (planches)** : Surya détection bulles → EasyOCR crop → **Gemma VLM** si confiance basse.

| Piste | Intérêt | Risque |
|-------|---------|--------|
| Gemma sur zones OCR faibles TRACE-D | Meilleure transcription scans / mangas dans PDF | Latence, ne pas casser PDF natifs (fitz) |
| SAM TRACE-D | Segmentation bulles/encre sur scans BD | TRACE-D ≠ planches ; risque sur docs texte |
| Réutiliser `trace_c_text.extract` sur pages TRACE-D raster | Un seul pipeline OCR | Couplage codecs |

**Recommandation** : brancher Gemma en **fallback** dans `_classify_zone` quand `avg_conf < 0.55` (comme TRACE-C), sans toucher au chemin PDF natif. SAM seulement si TRACE-D encode des planches BD (alors router vers TRACE-C).
