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
├── demo-shop przykładowa aplikacja z celowymi błędami (profil demo)
└── mailpit   skrzynka testowa: maile wysyłane przez sklep demo (profil demo)
```

Pipeline (`agent/src/qa_agent/graph.py`):

```
prepare -> [maintain × czerwony plik bazowy] -> discover -> explore × funkcja -> journeys -> plan
        -> [pauza na przegląd zakresu] -> author × funkcja/ścieżka -> gate -> [fix × plik z błędami]
        -> verify × defekt -> stabilize -> report
```

| Faza | Co robi | Wynik |
|---|---|---|
| **prepare** | Bez LLM: reset środowiska (hook z `target.yaml`), kopia dokumentów do przebiegu. W trybie przyrostowym uruchamia stary zestaw i liczy różnicę w wymaganiach | `docs-snapshot/`, lista czerwonych testów |
| **maintain** | Tylko w trybie przyrostowym: osobna sesja na każdy czerwony plik. Rozstrzyga, czy zmienił się interfejs (naprawa lokatorów), aplikacja (regresja, czyli defekt) czy wymaganie (nowa asercja) | sekcja „Utrzymanie zestawu” |
| **discover** | Spisuje wymagania z dokumentów (każde kryterium akceptacji osobno), przechodzi nawigację każdą rolą, znajduje funkcje biznesowe | wymagania, mapa aplikacji, notatki |
| **explore** | Osobna sesja na każdą funkcję, od najwyższego ryzyka: walidacje, granice, uprawnienia, stany, maile, dokumenty, API. Przy każdej regule podaje źródło, a niejasności zapisuje jako pytania | reguły biznesowe, pytania, pierwsze defekty |
| **journeys** | Ścieżki przez kilka funkcji i ról (zakup → zamówienie → mail → panel admina): czy wartości przechodzą poprawnie między krokami | ścieżki end-to-end |
| **plan** | Pisze Zakres Testów i przypadki metodami projektowania testów. Każde wymaganie dostaje przypadek albo wyłączenie z powodem; luki uzupełnia dodatkowa sesja | `test-scope.md`, `test-cases.csv` |
| **author** | Przechodzi każdy przypadek w przeglądarce, pisze test pytest-playwright i uruchamia go, aż będzie zielony albo czerwony przez defekt | `suite/tests/test_*.py` |
| **gate** / **fix** | Statyczna kontrola zestawu (bez LLM). Pliki z błędami (brak asercji, `sleep`, XPath, brak id przypadku, hasło w kodzie) wracają do agenta | sekcja „Jakość zestawu” |
| **verify** | Niezależna sesja odtwarza każdy defekt od zera i szuka kontrdowodów | `confirmed` / `not_reproducible` / `works_as_designed` |
| **stabilize** | Reset, kontrola statyczna i zestaw uruchomiony N razy (bez LLM), żeby wykryć niestabilne testy | stabilne / niestabilne / czerwone |
| **report** | Składa raporty deterministycznie, bez LLM | `report.md`, `defects.md`, `results.json` |

### Co odróżnia to od „klikacza”

- **Źródło oczekiwania (oracle).** Każdy przypadek i defekt ma źródło oczekiwania: `requirement` (cytuje
  id wymagania), `observed` (tak działa aplikacja) albo `inferred` (wniosek agenta). Przypadki bez
  wymagania trafiają na listę „Przypadki do potwierdzenia”, bo test może utrwalać błąd. Gdy dokumenty
  milczą albo są niejasne, agent zapisuje pytanie i założenie, z którym testuje („Pytania do analityka”).
- **Śledzenie wymagań.** Narzędzia odrzucają przypadek z nieznanym id wymagania. Macierz w `test-scope.md`
  pokazuje dla każdego wymagania przypadki, testy, defekty i status (spełnione, niespełnione, tylko
  ręczne, bez przypadków, wyłączone z powodem).
- **Dane testowe bez kolizji.** Kilka kont jednej roli w `target.yaml` tworzy pulę: równoległe sesje
  dostają różne konta, a `run_tests(accounts=...)` uruchamia testy na koncie danej sesji. Opcjonalny
  hook `reset` przywraca środowisko przed przebiegiem i przed końcowym uruchomieniem zestawu. Fixture
  `cleanup` sprząta po teście.
- **Efekty poza ekranem.** Maile (`mail_list`, `mail_read`, fixture `mailbox`), pobierane pliki
  (`browser_download` z tekstem CSV i PDF, `page.expect_download()`) oraz stan API (`browser_fetch` z
  ciasteczkami sesji, `page.request`).
- **Jakość testów jako bramka.** `write_test` od razu zwraca uwagi z kontroli statycznej, a faza `gate`
  odsyła pliki z błędami do poprawy.
- **Utrzymanie zamiast pisania od zera.** `run --baseline <run-id>` zaczyna od mapy, przypadków i zestawu
  poprzedniego przebiegu. Czerwone testy klasyfikuje (zmiana interfejsu, regresja, zmiana wymagania).
  Bada tylko nowe i zmienione funkcje i dopisuje testy tylko do przypadków bez testu.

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
just eval <run-id>                 # wynik względem znanych defektów sklepu demo
```

W sklepie demo są trzy domyślnie włączone defekty względem `demo/docs/requirements.md`: kod rabatowy
działa wielokrotnie, brak limitu 10 sztuk i darmowa dostawa „od 200 zł” liczona bez progu 200,00 zł.
Pięć kolejnych (D4–D8: format kodu pocztowego, cudze zamówienie, suma w mailu bez dostawy, powrót po
logowaniu, rabat po opróżnieniu koszyka) włącza `just demo-variant D4,D5,D6`.

## Pomiar skuteczności

`just eval <run-id> [--active D4,D5,D6]` porównuje potwierdzone defekty przebiegu z listą
`demo/defects.yaml`. Lista leży poza `demo/docs`, więc agent jej nie widzi. Wynik trafia do
`runs/<run-id>/eval.md` i `eval.json`:

| Miara | Znaczenie |
|---|---|
| recall | ile włączonych defektów agent znalazł i potwierdził |
| precision | ile potwierdzonych zgłoszeń to znane defekty (reszta: dodatkowy defekt, duplikat albo fałszywy alarm) |
| guarded | ile znalezionych defektów ma czerwony test regresyjny |
| verifier misses | znane defekty zgłoszone, ale odrzucone przez weryfikatora |

Zmiany promptów i skilli warto porównywać na tym samym wariancie demo (koszt przebiegu jest w raporcie).

## Tryb przyrostowy

```bash
just run --baseline <poprzedni-run-id>
```

Nowy przebieg dostaje kopię zestawu, mapy, wymagań i przypadków z przebiegu bazowego. `prepare` uruchamia
stary zestaw i liczy różnicę dokumentów (`docs-snapshot/` obu przebiegów). `maintain` naprawia albo
klasyfikuje czerwone testy. `discover` zapisuje tylko nowe, zmienione i usunięte funkcje. `plan` dopisuje
przypadki i wycofuje nieaktualne, a `author` pisze testy tylko dla przypadków bez testu.

## Własna aplikacja

1. `target.yaml`: adres (`http://host.docker.internal:<port>` dla aplikacji na hoście), dodatkowe
   hosty (API, SSO), `exclude_paths`, `forbidden_actions` (regexy na nazwy przycisków, np.
   „Usuń konto”), konta testowe (`role`, `username`, `password_env`, opcjonalnie `id`; kilka kont
   jednej roli tworzy pulę), `language` (pl/en), `focus` (np. „moduł faktur po zmianie X”) i `rules`.
   Opcjonalnie: `reset` (hook HTTP przywracający dane testowe) i `mailbox` (API Mailpit lub zgodne).
2. `.env.credentials`: hasła kont (`QA_<ROLE>_PASSWORD=...`). Czyta je tylko sandbox. Model wpisuje
   `${secret:<rola>}`, a sandbox podmienia to na hasło i maskuje je w odpowiedziach.
3. `.env`: `DOCS_DIR` (wymagania, user stories, specyfikacje) i opcjonalnie `SOURCE_DIR` (kod
   aplikacji). Oba katalogi są montowane tylko do odczytu w kontenerze agenta.
4. `just up && just run`.

## Wyniki: `runs/<run-id>/`

| Plik | Zawartość |
|---|---|
| `report.md` | podsumowanie: funkcje, przypadki, testy, potwierdzone defekty, stabilność, luki, koszt |
| `test-scope.md` | **Zakres Testów**: cel, w zakresie i poza nim, ryzyka, założenia, kryteria wejścia i wyjścia, macierz funkcja × priorytet, śledzenie wymagań, pytania do analityka, przypadki do potwierdzenia, przypadki z krokami, wymaganiami i źródłem oczekiwania |
| `test-cases.csv` / `.json` | przypadki testowe do importu (TestRail, Xray, arkusz) |
| `app-map.md` | mapa aplikacji: funkcje, ścieżki end-to-end, role, reguły biznesowe, wymagania, notatki |
| `defects.md` | zweryfikowane defekty: kroki, oczekiwane i rzeczywiste, dowody (akcje, zrzuty, test) |
| `suite/` | **zestaw regresji**, samodzielny projekt pytest-playwright do skopiowania do repo aplikacji |
| `results/` | junit, trace'y Playwrighta i zrzuty z każdego uruchomienia zestawu |
| `actions/`, `screenshots/` | log akcji przeglądarki (lokatory) i zrzuty dowodowe |
| `transcripts/`, `results.json` | pełne logi sesji i wszystkie rekordy jako dane (wejście dla `--baseline` i `eval`) |
| `docs-snapshot/` | kopia dokumentów z chwili przebiegu (różnica w trybie przyrostowym) |
| `eval.md` / `eval.json` | wynik `just eval` |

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
- edycja przypadków i odpowiedzi na pytania podczas pauzy `--review-scope` (wczytanie przy `resume`);
- eksport do Jira, Xray i TestRail przez API, akcja GitHub Actions dla `regress`, trend wyników między przebiegami;
- twardy budżet kosztu przebiegu;
- dostępność (axe), Firefox i WebKit, widok mobilny.
