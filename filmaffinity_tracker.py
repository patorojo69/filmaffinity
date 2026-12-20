#!/usr/bin/env python3
"""Guarda las valoraciones de un listado de FilmAffinity y detecta cruces de umbral."""

from __future__ import annotations

import csv
import html
from html.parser import HTMLParser
import json
import os
from pathlib import Path
import re
import sys
import tempfile
import time
from datetime import date
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlparse
from urllib.request import HTTPCookieProcessor, Request, build_opener


PAGE_URL = (
    "https://www.filmaffinity.com/es/topgen.php"
    "?movietype=full&primaryCountries=0&fromyear=2026&toyear=2026"
    "&ratingcount=2&runtimemin=0&runtimemax=7"
    "&genres=-AN%2C-DO%2C-INF&orderby=avg&chv=0"
)
THRESHOLD = 6.0
DATA_DIR = Path(__file__).resolve().parent / "data"
SNAPSHOTS_DIR = DATA_DIR / "snapshots"
REPORTS_DIR = DATA_DIR / "reports"
REQUEST_DELAY_SECONDS = 1.0


class ScrapeError(RuntimeError):
    """Error retrieving or parsing the FilmAffinity results."""


class MovieCardParser(HTMLParser):
    """Extract movie cards from both the initial page and AJAX result fragments."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.depth = 0
        self.card: dict[str, object] | None = None
        self.card_depth: int | None = None
        self.title_container_depth: int | None = None
        self.capture: str | None = None
        self.capture_depth: int | None = None
        self.capture_parts: list[str] = []
        self.movies: list[dict[str, object]] = []

    def handle_starttag(
        self, tag: str, attrs: list[tuple[str, str | None]]
    ) -> None:
        next_depth = self.depth + 1
        attributes = dict(attrs)
        classes = set((attributes.get("class") or "").split())

        if tag == "div" and "movie-card-1" in classes and self.card is None:
            movie_id = attributes.get("data-movie-id")
            if movie_id:
                self.card = {"id": movie_id}
                self.card_depth = next_depth

        if self.card is not None:
            if tag == "img":
                if "nflag" in classes and attributes.get("alt"):
                    self.card["country"] = attributes["alt"]
                if attributes.get("data-srcset"):
                    self.card["poster"] = self._poster_url(
                        attributes.get("data-srcset", "")
                    )
            if tag == "span" and "mc-year" in classes and "year" not in self.card:
                self._begin_capture("year", next_depth)
            elif tag == "div" and "mc-director" in classes:
                self._begin_capture("director", next_depth)
            elif tag == "div" and "mc-cast" in classes:
                self._begin_capture("cast", next_depth)
            elif tag == "div" and "count" in classes and "votes" not in self.card:
                self._begin_capture("votes", next_depth)

            if tag == "div" and "mc-title" in classes:
                self.title_container_depth = next_depth
            elif (
                tag == "a"
                and self.title_container_depth is not None
                and "title" not in self.card
            ):
                self._begin_capture("title", next_depth)
            elif tag == "div" and "avg" in classes and "rating" not in self.card:
                self._begin_capture("rating", next_depth)

        self.depth = next_depth

    def handle_endtag(self, tag: str) -> None:
        if self.capture_depth == self.depth:
            value = " ".join("".join(self.capture_parts).split())
            if self.card is not None and self.capture is not None:
                if self.capture in ("director", "cast"):
                    value = value.rstrip(", ")
                if value:
                    self.card.setdefault(self.capture, value)
            self.capture = None
            self.capture_depth = None
            self.capture_parts = []

        if self.title_container_depth == self.depth:
            self.title_container_depth = None

        if self.card_depth == self.depth:
            self._finish_card()

        self.depth = max(0, self.depth - 1)

    def handle_data(self, data: str) -> None:
        if self.capture is not None:
            self.capture_parts.append(data)

    def _begin_capture(self, field: str, depth: int) -> None:
        if self.capture is not None:
            return
        self.capture = field
        self.capture_depth = depth
        self.capture_parts = []

    @staticmethod
    def _poster_url(srcset: str) -> str:
        candidates = re.findall(r"(https?://\S+?)\s+(\d+)w", srcset)
        if not candidates:
            return ""
        return max(candidates, key=lambda candidate: int(candidate[1]))[0]

    def _finish_card(self) -> None:
        if self.card is not None:
            movie_id = str(self.card.get("id", ""))
            title = str(self.card.get("title", "")).strip()
            raw_rating = str(self.card.get("rating", "")).strip()
            if not title or not raw_rating:
                raise ScrapeError(
                    f"No se pudo extraer título o nota de la ficha {movie_id}."
                )
            try:
                rating = float(raw_rating.replace(",", "."))
            except ValueError as exc:
                raise ScrapeError(
                    f"Nota no válida para {title!r}: {raw_rating!r}."
                ) from exc
            self.movies.append(
                {
                    "id": movie_id,
                    "title": title,
                    "rating": rating,
                    "country": str(self.card.get("country", "")),
                    "year": str(self.card.get("year", "")),
                    "votes": str(self.card.get("votes", "")),
                    "director": str(self.card.get("director", "")),
                    "cast": str(self.card.get("cast", "")),
                    "poster": str(self.card.get("poster", "")),
                    "url": f"https://www.filmaffinity.com/es/film{movie_id}.html",
                }
            )
        self.card = None
        self.card_depth = None
        self.title_container_depth = None
        self.capture = None
        self.capture_depth = None
        self.capture_parts = []


class MovieDetailsParser(HTMLParser):
    """Extract the Género and Sinopsis definition-list fields from a film page."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.in_dt = False
        self.dt_parts: list[str] = []
        self.pending_field: str | None = None
        self.dd_field: str | None = None
        self.dd_parts: list[str] = []
        self.details: dict[str, str] = {}

    def handle_starttag(
        self, tag: str, attrs: list[tuple[str, str | None]]
    ) -> None:
        if tag == "dt":
            self.in_dt = True
            self.dt_parts = []
        elif tag == "dd":
            self.dd_field = self.pending_field
            self.pending_field = None
            self.dd_parts = []

    def handle_endtag(self, tag: str) -> None:
        if tag == "dt":
            self.in_dt = False
            label = " ".join("".join(self.dt_parts).split()).casefold()
            if label in ("género", "genero", "sinopsis"):
                self.pending_field = "genre" if label != "sinopsis" else "synopsis"
        elif tag == "dd":
            if self.dd_field is not None:
                value = re.sub(r"\s+", " ", "".join(self.dd_parts)).strip()
                if value:
                    self.details[self.dd_field] = value
            self.dd_field = None
            self.dd_parts = []

    def handle_data(self, data: str) -> None:
        if self.in_dt:
            self.dt_parts.append(data)
        elif self.dd_field is not None:
            self.dd_parts.append(data)


def parse_movie_details(page_html: str) -> dict[str, str]:
    parser = MovieDetailsParser()
    parser.feed(page_html)
    parser.close()
    return parser.details


def parse_movies(page_html: str) -> list[dict[str, object]]:
    parser = MovieCardParser()
    parser.feed(page_html)
    parser.close()
    if not parser.movies:
        raise ScrapeError(
            "No se encontraron películas. La página puede haber cambiado "
            "o FilmAffinity puede estar mostrando una verificación anti-bots."
        )
    return parser.movies


def _page_setting(page_html: str, setting: str) -> int:
    match = re.search(rf'"{re.escape(setting)}"\s*:\s*(\d+)', page_html)
    if not match:
        raise ScrapeError(
            f"No se encontró {setting} en la página; no se puede paginar "
            "con seguridad."
        )
    return int(match.group(1))


def _ajax_form(offset: int) -> bytes:
    fields = [
        ("from", str(offset)),
        ("paramGrid[primaryCountries]", ""),
        ("paramGrid[genres][]", "-AN"),
        ("paramGrid[genres][]", "-DO"),
        ("paramGrid[genres][]", "-INF"),
        ("paramGrid[fromYear]", "2026"),
        ("paramGrid[toYear]", "2026"),
        ("paramGrid[runtimeMin]", "0"),
        ("paramGrid[runtimeMax]", "7"),
        ("paramGrid[minRatingCount]", "2"),
        ("paramGrid[movieFilterForm]", "full"),
        ("paramGrid[platforms]", ""),
        ("paramGrid[orderby]", "avg"),
        ("orderby", "avg"),
        ("showHeader", "0"),
    ]
    return urlencode(fields).encode("ascii")


def fetch_movies() -> list[dict[str, object]]:
    opener = build_opener(HTTPCookieProcessor())
    headers = {
        "User-Agent": "Mozilla/5.0 (compatible; FilmAffinityRatingTracker/1.0)",
        "Accept-Language": "es-ES,es;q=0.9",
    }

    try:
        request = Request(PAGE_URL, headers=headers)
        with opener.open(request, timeout=30) as response:
            page_html = response.read().decode(
                response.headers.get_content_charset() or "utf-8", errors="replace"
            )
            final_host = urlparse(response.geturl()).hostname or ""
            if not final_host.endswith("filmaffinity.com"):
                raise ScrapeError(
                    f"FilmAffinity redirigió a un dominio inesperado: {final_host}"
                )

        total_results = _page_setting(page_html, "tmResCount")
        page_size = _page_setting(page_html, "tmPageSize")
        if page_size <= 0 or total_results <= 0:
            raise ScrapeError("FilmAffinity devolvió un tamaño de lista no válido.")

        movies = parse_movies(page_html)
        seen_ids = {str(movie["id"]) for movie in movies}
        for offset in range(page_size, total_results, page_size):
            time.sleep(REQUEST_DELAY_SECONDS)
            request = Request(
                PAGE_URL,
                data=_ajax_form(offset),
                headers={
                    **headers,
                    "Accept": "text/html, */*; q=0.01",
                    "Content-Type": "application/x-www-form-urlencoded; charset=UTF-8",
                    "Origin": "https://www.filmaffinity.com",
                    "Referer": PAGE_URL,
                    "X-Requested-With": "XMLHttpRequest",
                },
                method="POST",
            )
            with opener.open(request, timeout=30) as response:
                fragment = response.read().decode(
                    response.headers.get_content_charset() or "utf-8",
                    errors="replace",
                )

            next_movies = parse_movies(fragment)
            duplicate_ids = seen_ids.intersection(
                str(movie["id"]) for movie in next_movies
            )
            if duplicate_ids:
                raise ScrapeError(
                    "La paginación repitió resultados; se cancela para no guardar "
                    "una captura incompleta."
                )
            seen_ids.update(str(movie["id"]) for movie in next_movies)
            movies.extend(next_movies)

        if len(movies) != total_results:
            raise ScrapeError(
                f"Se esperaban {total_results} resultados, pero se recibieron "
                f"{len(movies)}. No se guardará una captura incompleta."
            )
        for position, movie in enumerate(movies, start=1):
            movie["position"] = position
        return movies
    except HTTPError as exc:
        raise ScrapeError(f"FilmAffinity respondió con HTTP {exc.code}.") from exc
    except URLError as exc:
        raise ScrapeError(f"No se pudo conectar con FilmAffinity: {exc.reason}.") from exc
    except TimeoutError as exc:
        raise ScrapeError("Se agotó el tiempo de espera al consultar FilmAffinity.") from exc


def fetch_movie_details(
    changes: list[dict[str, object]],
) -> list[dict[str, object]]:
    if not changes:
        return changes

    opener = build_opener(HTTPCookieProcessor())
    headers = {
        "User-Agent": "Mozilla/5.0 (compatible; FilmAffinityRatingTracker/1.0)",
        "Accept-Language": "es-ES,es;q=0.9",
    }
    enriched_changes: list[dict[str, object]] = []
    try:
        for index, change in enumerate(changes):
            if index:
                time.sleep(REQUEST_DELAY_SECONDS)
            request = Request(str(change["url"]), headers=headers)
            with opener.open(request, timeout=30) as response:
                final_host = urlparse(response.geturl()).hostname or ""
                if not final_host.endswith("filmaffinity.com"):
                    raise ScrapeError(
                        f"FilmAffinity redirigió a un dominio inesperado: {final_host}"
                    )
                page_html = response.read().decode(
                    response.headers.get_content_charset() or "utf-8",
                    errors="replace",
                )

            details = parse_movie_details(page_html)
            if not details:
                raise ScrapeError(
                    f"No se encontraron los campos Género o Sinopsis en la ficha "
                    f"de {change['title']!r}; no se puede generar el informe completo."
                )
            enriched_changes.append({**change, **details})
    except HTTPError as exc:
        raise ScrapeError(
            f"FilmAffinity respondió con HTTP {exc.code} al consultar una ficha."
        ) from exc
    except URLError as exc:
        raise ScrapeError(
            f"No se pudo consultar la ficha en FilmAffinity: {exc.reason}."
        ) from exc
    except TimeoutError as exc:
        raise ScrapeError(
            "Se agotó el tiempo de espera al consultar una ficha de FilmAffinity."
        ) from exc
    return enriched_changes


def load_previous_snapshot(today: date) -> tuple[date, dict[str, dict[str, object]]] | None:
    SNAPSHOTS_DIR.mkdir(parents=True, exist_ok=True)
    candidates = sorted(SNAPSHOTS_DIR.glob("*.json"), reverse=True)
    for path in candidates:
        try:
            snapshot_date = date.fromisoformat(path.stem)
        except ValueError:
            continue
        if snapshot_date >= today:
            continue
        with path.open(encoding="utf-8") as file:
            data = json.load(file)
        if not isinstance(data, list):
            raise ScrapeError(f"Formato de captura anterior no válido: {path.name}.")
        return snapshot_date, {str(movie["id"]): movie for movie in data}
    return None


def find_threshold_changes(
    previous: dict[str, dict[str, object]],
    current: list[dict[str, object]],
) -> list[dict[str, object]]:
    changes: list[dict[str, object]] = []
    for movie in current:
        movie_id = str(movie["id"])
        old_movie = previous.get(movie_id)
        new_rating = float(movie["rating"])
        direction: str | None = None
        old_rating: float | None = None
        if old_movie is None and new_rating >= THRESHOLD:
            direction = "Nuevo en el listado (>=6,0)"
        elif old_movie is not None and float(old_movie["rating"]) < THRESHOLD <= new_rating:
            direction = "Supera o alcanza 6,0"
            old_rating = float(old_movie["rating"])
        elif old_movie is not None and float(old_movie["rating"]) >= THRESHOLD > new_rating:
            direction = "Baja de 6,0"
            old_rating = float(old_movie["rating"])
        if direction:
            changes.append(
                {
                    "direction": direction,
                    "id": movie_id,
                    "title": movie["title"],
                    "old_rating": old_rating,
                    "new_rating": new_rating,
                    "country": movie.get("country", ""),
                    "year": movie.get("year", ""),
                    "votes": movie.get("votes", ""),
                    "director": movie.get("director", ""),
                    "cast": movie.get("cast", ""),
                    "poster": movie.get("poster", ""),
                    "position": movie.get("position", ""),
                    "url": movie["url"],
                }
            )
    return changes


def _format_console_rating(rating: object | None) -> str:
    if rating is None:
        return "N/D"
    return f"{float(rating):.1f}"


def _save_snapshot(snapshot_date: date, movies: list[dict[str, object]]) -> Path:
    SNAPSHOTS_DIR.mkdir(parents=True, exist_ok=True)
    path = SNAPSHOTS_DIR / f"{snapshot_date.isoformat()}.json"
    temporary_path: str | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=SNAPSHOTS_DIR,
            delete=False,
            suffix=".tmp",
        ) as file:
            temporary_path = file.name
            json.dump(movies, file, ensure_ascii=False, indent=2)
            file.write("\n")
        os.replace(temporary_path, path)
    finally:
        if temporary_path and os.path.exists(temporary_path):
            os.unlink(temporary_path)
    return path


def _save_report(report_date: date, changes: list[dict[str, object]]) -> Path:
    REPORTS_DIR.mkdir(parents=True, exist_ok=True)
    path = REPORTS_DIR / f"cambios-{report_date.isoformat()}.csv"
    with path.open("w", encoding="utf-8-sig", newline="") as file:
        writer = csv.DictWriter(
            file,
            fieldnames=[
                "direction",
                "title",
                "old_rating",
                "new_rating",
                "url",
            ],
        )
        writer.writeheader()
        for change in changes:
            writer.writerow(
                {
                    "direction": change["direction"],
                    "title": change["title"],
                    "old_rating": (
                        f"{float(change['old_rating']):.1f}".replace(".", ",")
                        if change["old_rating"] is not None
                        else ""
                    ),
                    "new_rating": f"{float(change['new_rating']):.1f}".replace(".", ","),
                    "url": change["url"],
                }
            )
    return path


def _render_html_report(
    report_date: date,
    previous_date: date | None,
    changes: list[dict[str, object]],
) -> str:
    def display_rating(value: object) -> str:
        return f"{float(value):.1f}".replace(".", ",")

    current_display_date = report_date.strftime("%d/%m/%Y")
    previous_display_date = (
        previous_date.strftime("%d/%m/%Y") if previous_date is not None else None
    )
    if previous_display_date:
        comparison = (
            f"Comparativa de <time datetime=\"{previous_date.isoformat()}\">"
            f"{previous_display_date}</time> a <time "
            f"datetime=\"{report_date.isoformat()}\">{current_display_date}</time>"
        )
    else:
        comparison = (
            f"Captura inicial del <time datetime=\"{report_date.isoformat()}\">"
            f"{current_display_date}</time>; todavía no existe una captura "
            "anterior para comparar."
        )

    if changes:
        cards = []
        for change in changes:
            direction = str(change["direction"])
            is_new = direction == "Nuevo en el listado (>=6,0)"
            is_up = direction != "Baja de 6,0"
            badge_class = "up" if is_up else "down"
            rating_class = "" if is_up else " low"
            badge = (
                "Nuevo candidato"
                if is_new
                else "Entra en candidatas"
                if is_up
                else "Sale de candidatas"
            )
            old_rating = (
                display_rating(change["old_rating"])
                if change["old_rating"] is not None
                else "—"
            )
            poster = str(change.get("poster", ""))
            poster_html = (
                f'<img class="poster" src="{html.escape(poster, quote=True)}" '
                f'alt="Cartel de {html.escape(str(change["title"]))}">'
                if poster
                else '<div class="poster poster-empty" aria-hidden="true">Sin cartel</div>'
            )
            details = []
            if change.get("year"):
                details.append(str(change["year"]))
            if change.get("country"):
                details.append(str(change["country"]))
            if change.get("votes"):
                details.append(f'{change["votes"]} votos')
            details_html = (
                f'<p class="details">{html.escape(" · ".join(details))}</p>'
                if details
                else ""
            )
            director_html = (
                f'<p><strong>Dirección:</strong> '
                f'{html.escape(str(change["director"]))}</p>'
                if change.get("director")
                else ""
            )
            cast_html = (
                f'<p><strong>Reparto:</strong> {html.escape(str(change["cast"]))}</p>'
                if change.get("cast")
                else ""
            )
            genre_html = (
                f'<p><strong>Género:</strong> '
                f'{html.escape(str(change.get("genre") or "No disponible"))}</p>'
            )
            synopsis_html = (
                f'<p class="synopsis"><strong>Sinopsis:</strong> '
                f'{html.escape(str(change.get("synopsis") or "No disponible"))}</p>'
            )
            position_html = (
                f'<span class="position">#{html.escape(str(change["position"]))}</span>'
                if change.get("position")
                else ""
            )
            cards.append(
                f"""
                <article class="movie-card">
                  <a class="poster-link" href="{html.escape(str(change["url"]), quote=True)}">
                    {poster_html}
                  </a>
                  <div class="movie-info">
                    <div class="heading">{position_html}
                      <h2><a href="{html.escape(str(change["url"]), quote=True)}">
                        {html.escape(str(change["title"]))}
                      </a></h2>
                    </div>
                    {details_html}
                    <p class="ratings"><span class="rating{rating_class}">{display_rating(change["new_rating"])}</span>
                      <span class="rating-change">{old_rating}
                      <span aria-hidden="true">→</span>
                      {display_rating(change["new_rating"])}</span>
                      <span class="badge {badge_class}">{badge}</span>
                    </p>
                    {director_html}
                    {cast_html}
                    {genre_html}
                    {synopsis_html}
                  </div>
                </article>
                """
            )
        results_html = "\n".join(cards)
        summary = (
            f"{len(changes)} título(s) han cruzado el umbral o han aparecido "
            f"con una nota igual o superior a "
            f"{display_rating(THRESHOLD)} desde la captura anterior."
        )
    elif previous_date is None:
        results_html = (
            '<p class="empty">Esta captura servirá como línea base. '
            "Los cambios aparecerán aquí en la próxima ejecución.</p>"
        )
        summary = "Línea base guardada."
    else:
        results_html = (
            '<p class="empty">No se han detectado títulos que crucen el umbral '
            f"de {display_rating(THRESHOLD)}.</p>"
        )
        summary = "Sin cambios en las candidatas."

    return f"""<!doctype html>
<html lang="es">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <meta name="description" content="Cambios diarios de valoraciones de FilmAffinity">
  <title>Seguimiento FilmAffinity — {current_display_date}</title>
  <style>
    :root {{ color-scheme: light; font-family: Arial, Helvetica, sans-serif;
      color: #252a34; background: #f3f5f8; }}
    * {{ box-sizing: border-box; }}
    body {{ margin: 0; }}
    header {{ color: #fff; background: #263d58; padding: 28px max(20px, calc((100% - 1040px) / 2)); }}
    header h1 {{ margin: 0 0 10px; font-size: clamp(1.35rem, 3vw, 2rem); }}
    header p {{ margin: 0; color: #e2eaf2; }}
    main {{ max-width: 1040px; margin: 26px auto; padding: 0 18px; }}
    .summary {{ margin: 0 0 18px; font-size: 1.05rem; }}
    .movie-card {{ display: flex; gap: 20px; margin: 14px 0; padding: 16px;
      background: #fff; border: 1px solid #e1e5eb; border-radius: 8px; }}
    .poster-link {{ flex: 0 0 112px; }}
    .poster {{ display: block; width: 112px; height: 160px; object-fit: cover;
      border-radius: 4px; background: #e8ebef; }}
    .poster-empty {{ display: grid; place-items: center; color: #6b7280; font-size: .85rem; }}
    .movie-info {{ min-width: 0; flex: 1; }}
    .heading {{ display: flex; align-items: baseline; gap: 9px; }}
    h2 {{ margin: 2px 0 8px; font-size: 1.25rem; }}
    a {{ color: #183e67; text-decoration: none; }}
    a:hover {{ text-decoration: underline; }}
    .position {{ color: #707783; }}
    .details {{ color: #666e78; margin: 0 0 10px; }}
    .ratings {{ display: flex; align-items: center; flex-wrap: wrap; gap: 12px; margin: 8px 0; }}
    .rating {{ display: inline-block; padding: 5px 10px; color: white; background: #4b7a56;
      border-radius: 4px; font-size: 1.15rem; font-weight: bold; }}
    .rating.low {{ background: #a23d37; }}
    .rating-change {{ color: #515966; font-variant-numeric: tabular-nums; }}
    .badge {{ border-radius: 20px; padding: 5px 10px; font-size: .85rem; font-weight: bold; }}
    .badge.up {{ background: #e0f3e5; color: #24633a; }}
    .badge.down {{ background: #fce7e5; color: #9c302a; }}
    .movie-info > p:not(.details):not(.ratings) {{ margin: 7px 0; line-height: 1.45; }}
    .empty {{ background: white; border-radius: 8px; padding: 22px; }}
    footer {{ max-width: 1040px; margin: 28px auto; padding: 0 18px; color: #68717d;
      font-size: .85rem; }}
    @media (max-width: 540px) {{
      .movie-card {{ gap: 12px; padding: 12px; }}
      .poster-link, .poster {{ width: 82px; }}
      .poster-link {{ flex-basis: 82px; }}
      .poster {{ height: 120px; }}
      .heading {{ align-items: flex-start; }}
      h2 {{ font-size: 1.05rem; }}
    }}
  </style>
</head>
<body>
  <header>
    <h1>Cambios de valoración en FilmAffinity</h1>
    <p>{comparison}</p>
  </header>
  <main>
    <p class="summary">{summary}</p>
    {results_html}
  </main>
  <footer>
    Las fichas muestran la información disponible en el listado de FilmAffinity.
    Solo se comparan títulos presentes en ambas capturas. Umbral: {display_rating(THRESHOLD)}.
  </footer>
</body>
</html>
"""


def _save_html_report(
    report_date: date,
    previous_date: date | None,
    changes: list[dict[str, object]],
) -> Path:
    REPORTS_DIR.mkdir(parents=True, exist_ok=True)
    path = REPORTS_DIR / f"cambios-{report_date.isoformat()}.html"
    path.write_text(
        _render_html_report(report_date, previous_date, changes),
        encoding="utf-8",
    )
    return path


def run_tracker() -> int:
    today = date.today()
    previous = load_previous_snapshot(today)
    movies = fetch_movies()
    changes = (
        find_threshold_changes(previous[1], movies) if previous is not None else []
    )
    changes = fetch_movie_details(changes)
    snapshot_path = _save_snapshot(today, movies)
    report_path = _save_report(today, changes)
    html_report_path = _save_html_report(
        today, previous[0] if previous is not None else None, changes
    )

    print(f"Captura guardada: {snapshot_path}")
    if previous is None:
        print("Primera captura: mañana se podrán comparar los cambios.")
    else:
        print(
            f"Comparación {previous[0].isoformat()} -> {today.isoformat()}: "
            f"{len(changes)} cambio(s)."
        )
        if not changes:
            print("No se detectaron cruces del umbral de 6,0.")
        for change in changes:
            print(
                f"- {change['direction']}: {change['title']} "
                f"({_format_console_rating(change['old_rating'])} -> "
                f"{_format_console_rating(change['new_rating'])}) {change['url']}"
            )
    print(f"Informe HTML: {html_report_path}")
    print(f"Informe CSV: {report_path}")
    return 0


def main() -> int:
    try:
        return run_tracker()
    except (ScrapeError, OSError, json.JSONDecodeError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
