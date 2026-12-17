# business-qa-agent

Autonomiczny agent QA do **testów biznesowych** aplikacji webowych. Agent klika po aplikacji
w prawdziwej przeglądarce i odkrywa, co ona robi. Potem spisuje **Zakres Testów** z przypadkami
testowymi, generuje z nich **zestaw testów regresyjnych** (pytest + Playwright), uruchamia go
i zgłasza defekty potwierdzone przez niezależnego weryfikatora.

Architektura pochodzi z `pentest-agent`, a pomysły z [Strix](https://github.com/usestrix/strix)
(Apache-2.0). Celem nie są tu podatności, tylko zgodność z wymaganiami biznesowymi.

## Jak to działa

```
compose (sieć lab)
├── agent     Python: LangGraph + Claude Agent SDK. Trzyma token LLM, nie zna haseł kont testowych.
│             Egress: tylko API Anthropic + sandbox. Bez Bash/web; dokumenty i kod read-only.
├── sandbox   Chromium (Playwright) + serwer narzędzi MCP + runner pytest. Bez tokenu LLM.
│             Egress: tylko hosty z target.yaml (iptables default-deny). Hasła z .env.credentials.
└── demo-shop przykładowa aplikacja z celowymi błędami (profil demo)
```

Pipeline (`agent/src/qa_agent/graph.py`):

```
discover -> explore × funkcja (równolegle) -> plan -> [pauza na przegląd zakresu]
         -> author × funkcja (równolegle) -> verify × defekt -> stabilize -> report
```

| Faza | Co robi | Wynik |
|---|---|---|
| **discover** | Przechodzi nawigację każdą rolą i znajduje funkcje biznesowe | mapa aplikacji (`record_feature`), notatki |
| **explore** | Osobna sesja na każdą funkcję, od najwyższego ryzyka: walidacje, granice, uprawnienia, stany. Porównuje z wymaganiami | reguły biznesowe, pierwsze defekty |
| **plan** | Pisze Zakres Testów i przypadki testowe metodami projektowania testów (klasy równoważności, wartości brzegowe, tablice decyzyjne, przejścia stanów, macierz ról) | `test-scope.md`, `test-cases.csv` |
| **author** | Przechodzi każdy przypadek w przeglądarce, pisze test pytest-playwright i uruchamia go, aż będzie zielony albo czerwony przez defekt | `suite/tests/test_*.py` |
| **verify** | Niezależna sesja odtwarza każdy defekt od zera i szuka kontrdowodów | `confirmed` / `not_reproducible` / `works_as_designed` |
| **stabilize** | Uruchamia cały zestaw N razy (bez LLM), żeby wykryć niestabilne testy | stabilne / niestabilne / czerwone |
| **report** | Składa raporty deterministycznie, bez LLM | `report.md`, `defects.md`, `results.json` |

### Jak agent klika

Sandbox wystawia przeglądarkę jako narzędzia MCP: `browser_open`, `browser_snapshot`,
`browser_click`, `browser_fill`, `browser_select`, `browser_check`, `browser_press`,
`browser_screenshot`, `browser_observations` (zapytania XHR, błędy konsoli) i kilka innych.

Model widzi stronę jako snapshot dostępności z refami (`page.aria_snapshot(mode="ai")`, np.
`button "Zapisz" [ref=e7]`) i klika po refach, a nie po współrzędnych czy CSS. Sandbox zamienia
każdy ref na odporny lokator Playwrighta (`Locator.normalize()` daje np.
`get_by_role("button", name="Zapisz")`, tak jak codegen) i zapisuje akcję w logu
(`actions/<sesja>.jsonl`). Z tych lokatorów agent pisze potem testy: test klika dokładnie w to,
w co kliknął agent.

Strix robi to inaczej: korzysta z CLI `agent-browser` w powłoce. Tu zamiast powłoki są typowane
narzędzia MCP, bo każde żądanie strony przechodzi przez router zakresu, kliknięcia przez strażnika
zakazanych akcji, a hasła nigdy nie trafiają do modelu.

### Co wzięliśmy ze Strix

| Strix | Tutaj |
|---|---|
| graf agentów, root deleguje do specjalistów | LangGraph: deterministyczne fazy z równoległymi sesjami na funkcję i defekt |
| `coverage` ledger (outcome + uzasadnienie luk) | `record_coverage` z uzasadnieniem dla `not_tested` i `blocked`; luki w raporcie |
| `test_objects` (rejestr obiektów utworzonych przez test) | `register_test_data`: wolno zmieniać tylko zarejestrowane dane |
| notes, todo, skills ładowane na żądanie | `add_note`, skille w `agent/workspace/.claude/skills` |
| walidacja kandydatów, kontrdowody | faza `verify`: świeża sesja, dowody wymagane przy `confirmed` |
| `action_approvals` | `forbidden_actions` w `target.yaml`, egzekwowane w sandboksie |
| agent-browser (snapshot + refy) | Playwright `aria_snapshot(mode="ai")` + `get_by_ref` + `normalize()` |

## Szybki start (demo)

Wymagania: Docker Desktop, `just`, opcjonalnie `uv` (testy lokalne).

```bash
just init      # .env (z losowym SANDBOX_TOKEN), .env.credentials, target.yaml, runs/
# .env: wklej token z `claude setup-token` (CLAUDE_CODE_OAUTH_TOKEN) albo ANTHROPIC_API_KEY
# .env: DOCS_DIR=./demo/docs   (wymagania sklepu demo)
just build
just demo      # sklep demo (http://localhost:8080) + sandbox
just check     # sandbox, firewall, uwierzytelnienie
just run --review-scope        # zatrzyma się po Zakresie Testów
#   przejrzyj runs/<run-id>/test-scope.md, potem:
just resume <run-id>
just regress <run-id> --repeat 3   # sam zestaw regresji, bez LLM
```

W sklepie demo są trzy celowe defekty względem `demo/docs/requirements.md`: kod rabatowy działa
wielokrotnie, brak limitu 10 sztuk i darmowa dostawa „od 200 zł” liczona bez progu 200,00 zł.
Dobry przebieg je znajduje.

## Własna aplikacja

1. `target.yaml`: adres (`http://host.docker.internal:<port>` dla aplikacji na hoście), dodatkowe
   hosty (API, SSO), `exclude_paths`, `forbidden_actions` (regexy na nazwy przycisków, np.
   „Usuń konto”), konta testowe (`role`, `username`, `password_env`), `language` (pl/en), `focus`
   (np. „moduł faktur po zmianie X”) i `rules`.
2. `.env.credentials`: hasła kont (`QA_<ROLE>_PASSWORD=...`). Czyta je tylko sandbox. Model wpisuje
   `${secret:<rola>}`, a sandbox podmienia to na hasło i maskuje je w odpowiedziach.
3. `.env`: `DOCS_DIR` (wymagania, user stories, specyfikacje) i opcjonalnie `SOURCE_DIR` (kod
   aplikacji). Oba katalogi są montowane tylko do odczytu w kontenerze agenta.
4. `just up && just run`.

## Wyniki: `runs/<run-id>/`

| Plik | Zawartość |
|---|---|
| `report.md` | podsumowanie: funkcje, przypadki, testy, potwierdzone defekty, stabilność, luki, koszt |
| `test-scope.md` | **Zakres Testów**: cel, w zakresie i poza nim, ryzyka, założenia, kryteria wejścia i wyjścia, macierz funkcja × priorytet, przypadki z krokami i powiązaniem z wymaganiami |
| `test-cases.csv` / `.json` | przypadki testowe do importu (TestRail, Xray, arkusz) |
| `app-map.md` | mapa aplikacji: funkcje, role, reguły biznesowe, notatki |
| `defects.md` | zweryfikowane defekty: kroki, oczekiwane i rzeczywiste, dowody (akcje, zrzuty, test) |
| `suite/` | **zestaw regresji**, samodzielny projekt pytest-playwright do skopiowania do repo aplikacji |
| `results/` | junit, trace'y Playwrighta i zrzuty z każdego uruchomienia zestawu |
| `actions/`, `screenshots/` | log akcji przeglądarki (lokatory) i zrzuty dowodowe |
| `transcripts/`, `results.json` | pełne logi sesji i wszystkie rekordy jako dane |

Kod wyjścia `run`: 2, gdy są potwierdzone defekty, więc nadaje się do CI. Kod wyjścia `regress`:
1, gdy któryś test nie przechodzi.

## Bezpieczeństwo

| Warstwa | Co robi |
|---|---|
| Firewall sandboksa | iptables default-deny; dozwolone tylko IP z `target.yaml`, rozwiązywane przy starcie |
| Router przeglądarki | każde żądanie strony (nie tylko nawigacja) spoza zakresu albo z `exclude_paths` jest przerywane i trafia do `browser_observations` |
| Zakazane akcje | kliknięcie elementu pasującego do `forbidden_actions` jest odrzucane z powodem |
| Sekrety | hasła istnieją tylko w sandboksie; model widzi placeholder, odpowiedzi są maskowane |
| Rozdział kontenerów | token LLM nie trafia tam, gdzie działa przeglądarka i wygenerowane testy |
| Firewall agenta | tylko API Anthropic i sandbox, więc prompt injection ze strony nie wyśle danych gdzie indziej |
| Uprawnienia SDK | `permission_mode=dontAsk`, jawna allowlista; Bash, Write i Web wyłączone; Read/Grep tylko w dokumentach, kodzie i workspace |
| Kontenery | `cap_drop: ALL`, `no-new-privileges`, setpriv bez capabilities, limity CPU/RAM/PID |

Znane ograniczenie: Docker DNS rozwiązuje nazwy zewnętrzne, więc wyciek danych przez zapytania DNS
jest teoretycznie możliwy. W labie lokalnym to akceptowalne ryzyko.

## Rozwój

```bash
just test               # testy jednostkowe + ruff (bez Dockera i LLM)
just demo && just test-integration   # prawdziwy Chromium kontra sklep demo, w obrazie sandboksa
```

Gdy Docker zgłasza „all predefined address pools have been fully subnetted”, dodaj lokalny
`compose.override.yaml` (jest w `.gitignore`) z wolną podsiecią dla sieci `lab`
(`networks.lab.ipam.config[0].subnet`).

Na Windowsie testy uruchamiaj przez `uv run python -m pytest`, bo Smart App Control blokuje świeży
`pytest.exe`.

Pomysły na dalszy rozwój:
- tryb przyrostowy: dopisywanie testów do istniejącego `suite/` po zmianie w aplikacji (diff wymagań);
- edycja przypadków podczas pauzy `--review-scope` (wczytanie poprawionego `test-cases.json` przy `resume`);
- testy API obok UI (zapytania z `browser_observations`);
- eksport do Xray/TestRail przez API.
