import unittest
from datetime import date
from pathlib import Path

import filmaffinity_tracker as tracker


class MovieParsingTests(unittest.TestCase):
    def test_parses_both_supplied_html_files(self):
        project_dir = Path(__file__).resolve().parent
        first_page = tracker.parse_movies(
            (project_dir / "codigo html primera pagina.html").read_text(
                encoding="utf-8"
            )
        )
        second_page = tracker.parse_movies(
            (project_dir / "codigo html segunda pagina.html").read_text(
                encoding="utf-8"
            )
        )

        self.assertEqual(len(first_page), 30)
        self.assertEqual(
            {movie["id"] for movie in first_page},
            {movie["id"] for movie in second_page},
        )
        self.assertTrue(all(isinstance(movie["rating"], float) for movie in first_page))
        first_movie = first_page[0]
        self.assertEqual(first_movie["country"], "España")
        self.assertEqual(first_movie["year"], "2026")
        self.assertEqual(first_movie["votes"], "27.186")
        self.assertIn("Los Javis", first_movie["director"])
        self.assertIn("Guitarricadelafuente", first_movie["cast"])
        self.assertIn("-large.jpg", first_movie["poster"])

    def test_detects_both_directions_at_the_threshold(self):
        previous = {
            "1": {"id": "1", "title": "Sube", "rating": 5.9},
            "2": {"id": "2", "title": "Baja", "rating": 6.0},
            "3": {"id": "3", "title": "Igual", "rating": 5.5},
        }
        current = [
            {"id": "1", "title": "Sube", "rating": 6.0, "url": "https://example/1"},
            {"id": "2", "title": "Baja", "rating": 5.9, "url": "https://example/2"},
            {"id": "3", "title": "Igual", "rating": 5.5, "url": "https://example/3"},
            {"id": "4", "title": "Nuevo", "rating": 8.0, "url": "https://example/4"},
            {"id": "5", "title": "Nuevo bajo", "rating": 5.9, "url": "https://example/5"},
        ]

        changes = tracker.find_threshold_changes(previous, current)

        self.assertEqual(
            [change["title"] for change in changes], ["Sube", "Baja", "Nuevo"]
        )
        self.assertEqual(changes[0]["direction"], "Supera o alcanza 6,0")
        self.assertEqual(changes[1]["direction"], "Baja de 6,0")
        self.assertEqual(changes[2]["direction"], "Nuevo en el listado (>=6,0)")
        self.assertIsNone(changes[2]["old_rating"])

    def test_reads_pagination_settings_from_page(self):
        page_html = '<script>favars={"tmPageSize":30,"tmResCount":285};</script>'

        self.assertEqual(tracker._page_setting(page_html, "tmPageSize"), 30)
        self.assertEqual(tracker._page_setting(page_html, "tmResCount"), 285)

    def test_parses_genre_and_synopsis_from_film_page(self):
        page_html = """
        <dl>
          <dt>Género</dt>
          <dd><a>Drama</a>. <a>Thriller</a> | <a>Misterio</a></dd>
          <dt>Sinopsis</dt>
          <dd>Una historia con <strong>un giro</strong> inesperado.</dd>
        </dl>
        """

        details = tracker.parse_movie_details(page_html)

        self.assertEqual(details["genre"], "Drama. Thriller | Misterio")
        self.assertEqual(details["synopsis"], "Una historia con un giro inesperado.")

    def test_formats_missing_previous_rating_for_new_candidate(self):
        self.assertEqual(tracker._format_console_rating(None), "N/D")
        self.assertEqual(tracker._format_console_rating(7.6), "7.6")

    def test_html_report_shows_both_comparison_dates_and_movie_details(self):
        report = tracker._render_html_report(
            date(2026, 11, 29),
            date(2026, 11, 28),
            [
                {
                    "direction": "Supera o alcanza 6,0",
                    "title": "Película <prueba>",
                    "old_rating": 5.9,
                    "new_rating": 6.0,
                    "country": "España",
                    "year": "2026",
                    "votes": "123",
                    "director": "Dirección",
                    "cast": "Actriz",
                    "genre": "Drama. Thriller",
                    "synopsis": "Una historia con un giro inesperado.",
                    "poster": "https://example.test/poster.jpg",
                    "position": 12,
                    "url": "https://example.test/film.html",
                },
                {
                    "direction": "Nuevo en el listado (>=6,0)",
                    "title": "Nueva película",
                    "old_rating": None,
                    "new_rating": 7.6,
                    "url": "https://example.test/new.html",
                },
            ],
        )

        self.assertIn("datetime=\"2026-11-28\">28/11/2026", report)
        self.assertIn("datetime=\"2026-11-29\">29/11/2026", report)
        self.assertIn("Película &lt;prueba&gt;", report)
        self.assertIn("123 votos", report)
        self.assertIn("Dirección:", report)
        self.assertIn("Reparto:", report)
        self.assertIn("<strong>Género:</strong> Drama. Thriller", report)
        self.assertIn(
            "<strong>Sinopsis:</strong> Una historia con un giro inesperado.", report
        )
        self.assertIn("5,9", report)
        self.assertIn("6,0", report)
        self.assertIn("Nuevo candidato", report)
        self.assertIn("—", report)


if __name__ == "__main__":
    unittest.main()
