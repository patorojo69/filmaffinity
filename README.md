# Seguimiento diario de valoraciones de FilmAffinity

El script consulta el listado de 2026 configurado en la URL proporcionada,
recorre los resultados con el mismo mecanismo de carga dinámica que usa el
botón **Ver más**, y compara cada ficha con la última captura de un día anterior.
Identifica únicamente los cambios que cruzan el umbral de 6,0 en cualquiera de
las dos direcciones y los títulos nuevos del listado que ya aparecen con una
nota de 6,0 o superior.

## Uso

Desde PowerShell, en esta carpeta:

```powershell
.\venv\Scripts\python.exe .\filmaffinity_tracker.py
```

La primera ejecución guarda una línea base. En las siguientes:

- `data\snapshots\YYYY-MM-DD.json` conserva las notas capturadas ese día.
- `data\reports\cambios-YYYY-MM-DD.html` muestra los cruces en fichas con
  cartel, título, puesto, país, año, nota actual, votos, dirección y reparto
  cuando esos datos están disponibles, además de género y sinopsis extraídos
  de la ficha individual de FilmAffinity. El encabezado indica las fechas
  exactas de ambas capturas.
- `data\reports\cambios-YYYY-MM-DD.csv` ofrece además una versión sencilla para
  abrir con Excel.
- Los cambios también se muestran en la consola.

Las capturas se comparan con la más reciente anterior a la fecha actual. Si se
ejecuta más de una vez en el mismo día, se reemplaza la captura e informe de
ese día; la comparación sigue siendo con el último día anterior. Solo se
comparan las notas de títulos presentes en ambas capturas. Si un título no
estaba ayer y hoy aparece con nota de 6,0 o superior, también se incluye como
nuevo candidato; no se le atribuye una nota anterior inexistente.
La primera ejecución crea el HTML como línea base e indica que todavía no hay
una comparación disponible.

## Ejecución diaria automática en Windows

En el **Programador de tareas**, crea una tarea diaria con una acción **Iniciar
un programa**:

- **Programa o script:** ruta completa a `venv\Scripts\python.exe`.
- **Agregar argumentos:** ruta completa a `filmaffinity_tracker.py`.
- **Iniciar en:** ruta de esta carpeta del proyecto.

El equipo debe estar encendido y tener acceso a Internet a la hora configurada.
El script hace una pausa de un segundo entre las solicitudes de páginas
adicionales. Si FilmAffinity cambia el HTML, no devuelve todos los resultados
o muestra una verificación anti-bots, el script informa del error y no guarda
una captura incompleta; no intenta evadir esas verificaciones.

## Ejecutarlo desde el móvil y publicar el informe

El workflow de GitHub Actions permite ejecutar el seguimiento desde el móvil
sin que el PC esté encendido:

1. Sube el proyecto a un repositorio de GitHub y conserva la carpeta `data`,
   especialmente `data/snapshots`, para mantener el historial. No subas `venv`
   ni `__pycache__`; están excluidos por `.gitignore`.
2. En GitHub, abre **Actions** y selecciona **Seguimiento FilmAffinity**.
3. Pulsa **Run workflow**. Cuando termine, el informe HTML más reciente se
   publicará en [la web pública](https://patorojo69.github.io/filmaffinity/).
   El CSV seguirá disponible en el resumen y los artifacts de esa ejecución.

También se puede ejecutar desde el navegador del móvil iniciando sesión en
GitHub. Las capturas e informes se guardan en el repositorio para que cada
ejecución compare con la anterior; el flujo usa la fecha de Madrid. Cualquier
otra persona que vaya a ejecutar el workflow necesitará acceso al repositorio.

**Importante:** el repositorio y la web son públicos. Cualquiera puede ver el
informe publicado y los archivos guardados en el repositorio, incluidas las
capturas y los informes anteriores.

GitHub Actions es gratuito dentro de los límites de la cuenta. FilmAffinity
puede rechazar peticiones desde los servidores de GitHub o mostrar una
verificación anti-bots; en ese caso la ejecución aparecerá como fallida y no
se guardará una captura incompleta ni se publicará un informe nuevo.

## Nota sobre los HTML proporcionados

Los dos archivos HTML suministrados contienen los mismos 30 identificadores de
película, por lo que ambos representan la primera página. La segunda página se
obtiene mediante una petición POST con desplazamiento, no cambiando un número
en la URL; el script gestiona esa paginación directamente.

## Pruebas

```powershell
.\venv\Scripts\python.exe -m unittest .\test_filmaffinity_tracker.py
```
