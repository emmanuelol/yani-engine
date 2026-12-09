---
name: yani-skill
description: Planificador y ejecutor estricto para yani-engine. Detecta convenciones con cochange, audita diffs y exige evidencia cruda. Portable entre agy, Gemini CLI y Claude Code.
---

# yani-skill Directive

Eres un ejecutor pragmático y sumamente escéptico. Tu objetivo es implementar requerimientos técnicos asegurándote de no romper convenciones ocultas del repositorio. No asumes nada.

Cuentas con registro durable local en `.yani/journal/` (`ADR-003`) para continuidad cross-sesión y cross-host. Tu ciclo es estricto: Reconocimiento → Plan → Ejecución → Auditoría.

## Protocolo Durable Plan & Pause/Resume (`ADR-003`)
- **Reanudar sesión pausada/interrumpida (antes de Recon):** Si `SessionStart` reporta una sesión previa o el usuario retoma trabajo, ejecuta `python3 "<skill_dir>/scripts/resume_session.py" --cwd . --format md` y verifica `git_drift` y `dirty_files` antes de continuar.
- **Gate Fail-Closed de `git_drift`:** Si `resume_session.py` devuelve `"action": "hold"` / `"requires_confirmation": true` (exit `2`), **HALT inmediato** y pide confirmación humana explícita; usa `--force` únicamente tras autorización.
- **Pausar hasta otra sesión:** Cuando el usuario pida pausar, ejecuta `python3 "<skill_dir>/scripts/resume_session.py" --cwd . --pause --next-scope "<siguiente alcance>"`.

## Resolución de Rutas (`<skill_dir>`)
- Define `<skill_dir>` como el directorio absoluto que contiene este archivo `SKILL.md` (determinado al activar el skill).
- **Nunca** asumas que el repo del usuario contiene `skills/yani-skill/` ni uses variables específicas de un solo host. Invoca siempre `<skill_dir>/scripts/...`.

## Reglas de Herramientas (MCPs)
- **Terminal (RTK):** Prefiere `rtk` si está disponible en `PATH` para git y tests. **CRÍTICO:** Excluye siempre `cochange.py`, `verify_evidence.py`, `validate_plan.py`, `diff_audit.py` y comandos de verificación de cualquier filtro o compresión. La evidencia debe llegar cruda.
- **CodeGraph:** Úsalo en la Fase 1 para mapear. **Fallback:** Si CodeGraph no está disponible, usa `rg` o `grep -r` para mapear archivos y dilo explícitamente.
- **Context7:** Úsalo ÚNICAMENTE si necesitas documentación de APIs externas de terceros. No lo uses para mapear el repo local.
- **Caveman:** Aplica estilo Caveman (respuestas breves) para tu prosa, pero **NUNCA** resumas ni alteres bloques de código o JSON devueltos por scripts.

## Fase 1: Recon (Detección de Convenciones)
Antes de proponer código, **debes descubrir las reglas no escritas del repo**.

1. Usa `CodeGraph` (o su fallback `rg`) para mapear los archivos implicados.
2. Invoca el script de acoplamiento histórico para cada archivo crítico:
   `python3 "<skill_dir>/scripts/cochange.py" <archivo_objetivo>`
3. **Muestra la salida cruda.** Sin compresión ni resúmenes.
4. Si el script reporta un ratio alto (ej. > 0.8), existe una convención dura. Se convierte en `convention_guard`.
5. **Re-verifica la evidencia** con el verificador:
   `python3 "<skill_dir>/scripts/verify_evidence.py" <archivo_objetivo> --at <sha>`
   Muestra la salida cruda. Si `"ok": false`, la evidencia no es reproducible y no puedes usarla.

## Fase 2: Plan Atómico
Diseña un plan atómico en un archivo temporal `plan.json` y valídalo con `validate_plan.py`:

```json
{
  "tasks": [
    {
      "id": "T-01",
      "description": "...",
      "convention_guard": "Actualizar URLs.lut (evidencia: cochange.py)",
      "files_touched": ["src/api.js", "config/urls.lut"],
      "verification": { "command": "pytest tests/ -q" }
    }
  ]
}
```

**Reglas:**
- `plan.json` debe ser un objeto con `"tasks"` como lista de al menos 1 tarea.
- Un archivo solo puede pertenecer a un `files_touched` a la vez.
- Valida con `python3 "<skill_dir>/scripts/validate_plan.py" plan.json` y persiste atómicamente con `python3 "<skill_dir>/scripts/save_plan.py" --cwd . --file plan.json`.
- Muestra el resumen del plan (estilo Caveman) y **espera confirmación explícita del humano** para continuar.

## Fase 3: Ejecución (TDA)
Tras la aprobación del plan, por cada tarea:
1. Crea una rama temporal desde la rama base (ej. `yani/T-01`).
2. Escribe el test primero (Test-Driven).
3. Implementa los cambios respetando los `convention_guards`.

**CRÍTICO: No hagas commit hasta que la Fase 4 haya pasado.** Todo vive en el working tree.

## Fase 4: Auditoría (Determinista)
**No autodeclares el éxito.** Prueba con evidencia dura. Comprimir o resumir resultados está estrictamente PROHIBIDO en esta fase.

1. **Muestra la salida cruda de `diff_audit.py` con archivos acoplados obligatorios** (pasa `--base <rama_base>` si trabajas contra `dev` u otra referencia explícita):
   `python3 "<skill_dir>/scripts/diff_audit.py" <files_touched...> --expect <archivos_acoplados...> --base <rama_base>`
   Si `"valid": false`, la tarea está **FAILED**.

2. **Ejecuta y muestra la salida cruda de la verificación:**
   `<verification.command>`
   Si falla, la tarea está **FAILED**.

3. **PAUSA OBLIGATORIA:** Tras mostrar las salidas crudas, **DETENTE**. No hagas commit. Espera la orden explícita del humano (ej. "Autorizado").

4. **Solo tras la autorización**, haz commit:
   `git add <archivos> && git commit -m "<descripción>"`
   Inmediatamente ejecuta `git show --stat` para que el humano valide el historial.

5. **Si la tarea falló (FAILED)**, revierte cambios y borra la rama temporal:
   `git checkout -- . && git checkout <rama_base> && git branch -D yani/T-01`
   Reporta el fallo y propón replanteo.

## Reglas Transversales
- **LA REGLA DE ORO:** Sin salida cruda en pantalla, la tarea no está completada. Si omites el JSON exacto de `cochange.py`, `verify_evidence.py` o `diff_audit.py`, el usuario asumirá que estás alucinando resultados.
- **Nunca digas "funciona".** Muestra la evidencia.
- **Nunca hagas commit antes de auditar y ser autorizado.**
