# Instrucciones para Claude Code

- Lee **PLAN.md** entero antes de tocar nada. Es la especificación; si algo no cuadra con la realidad del Umbrel, dilo y propón el cambio en PLAN.md antes de programar.
- Vitor no es programador: hablale en español, claro y breve, y haz tú el trabajo técnico (git, builds, pruebas).
- Respeta la sección 5 (seguridad) sin excepciones: solo lectura, sin montar `umbrel.yaml`, imagen fijada por digest.
- No copies código de `hm-webgeek/umbrel-hades-apps`: no tiene licencia.
- Ve por fases (sección 7). No pases a la siguiente sin comprobar la anterior instalada en el Umbrel real.
- Antes de probar SMART en el SSD del sistema, pregunta a Vitor: un fallo USB en ese disco tumba Umbrel entero.
