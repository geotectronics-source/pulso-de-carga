# Cómo trabajamos en el repositorio

`main` es lo que se entrega: el QR de la presentación abre este repositorio y la demo arranca con `docker compose up -d --build` desde un clon limpio. Por eso nada entra a `main` sin un PR.

## Flujo

1. Actualiza `main` y crea una rama corta para un solo cambio, por ejemplo `nombre/tema`:
   `git switch main && git pull && git switch -c nombre/tema`
2. Haz el cambio y corre las pruebas: `python pruebas.py` (necesita Node; sin Node, `python pruebas.py --sin-node`). Si el cambio toca la pila, levántala con `docker compose up -d --build` y revisa `docker compose ps`.
3. Sube la rama y abre el PR contra `main`: `git push -u origin nombre/tema`.
4. GitHub corre las pruebas en el PR (trabajo «pruebas»). Otro integrante lo revisa y lo aprueba.
5. Fusiona con **Squash and merge**; la rama se borra sola.

## Reglas de `main`

- Solo se cambia por PR: no se puede hacer push directo ni force-push.
- Para fusionar hacen falta las pruebas en verde y una aprobación de otro integrante.
- Si `main` avanzó mientras trabajabas, actualiza tu rama (`git pull --rebase origin main`) y vuelve a correr las pruebas.

## Antes de cambiar algo delicado

Las decisiones de diseño que no se deben romper (el cierre congelado, el rótulo de la hora, la promoción humana de modelos, los secretos solo en `.env`) están en [`docs/DECISIONES_TECNICAS.md`](../docs/DECISIONES_TECNICAS.md). Los secretos y los destinatarios reales nunca van al repositorio.
