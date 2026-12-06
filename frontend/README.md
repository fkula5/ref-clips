# Ref Clips — Vue + Quasar + TypeScript

Interfejs Vue obejmuje mecze, nagrania, wspólne oglądanie, kolejkę opisywania i bibliotekę klipów,
grupy i zestawy szkoleniowe, profile sędziów, arkusze ocen, samooceny, protokoły,
powiadomienia, administrację oraz strony publiczne. Dane i walidacja pochodzą z FastAPI.

## Co jest w Vue, a co zostaje po stronie serwera

W Vue: logowanie, odzyskiwanie i ustawianie hasła, wypisanie z podsumowań, publiczne linki do klipów i do
całych nagrań (`/s/<kod>`), mecze (lista, filtry, szczegóły, dodawanie, edycja, usuwanie, wgrywanie nagrań,
protokoły, komentarze), analiza nagrania (znaczniki, kwarty, szybki klip, notatki, wspólne oglądanie),
udostępnianie całego nagrania (wybór ważności, link pokazywany raz, lista aktywnych linków z unieważnianiem),
opisywanie znaczników, biblioteka klipów i szczegóły klipu (opis, tagi, oceny, komentarze, linki do klipów,
zestawy, ponowne cięcie, usuwanie), filtr tagów w bibliotece i na karcie meczu, klipy bez meczu (dodawanie z
kontrolą pliku i postępem konwersji, znacznik „bez meczu”, filtr „Źródło”, edycja ligi, funkcji i sędziego), grupy
i zestawy szkoleniowe, arkusze ocen, samooceny, profile sędziów, powiadomienia i ich ustawienia, administracja
(użytkownicy, kategorie, elementy arkusza, ligi, tagi, retencja i dysk z listą odrzuconych uploadów, „Trwające”
i „Dziennik”).

Samoocena meczu spoza systemu (`/self-assessments/new`, wpisywany nagłówek i klipy ręczne, podgląd, wysyłka, PDF
i ZIP po wysłaniu) też jest w Vue. Interfejs klasyczny został usunięty. Serwer renderuje już tylko pobrania i strony poza aplikacją: pobrania plików (MP4, ZIP, PDF) są zwykłymi
odnośnikami do serwera, a eksport ZIP i poprawianie granic klipów działają tylko przy `REFCLIPS_V2_FEATURES=1`.

## Struktura frontendu

```text
src/
  App.vue                 RouterView i ekran startowego ładowania
  main.ts                 rejestracja Vue, Quasara i routera
  router/                 trasy, ochrona sesji, tytuły stron
  layouts/                wspólny układ aplikacji
  views/                  widoki logowania, meczów i błędów
  components/
    common/               elementy współdzielone
    layout/               nagłówek i menu
    matches/              filtry i element listy meczów
  composables/            sesja oraz pobieranie i filtrowanie meczów
  api/                    klient HTTP oraz endpointy logowania i meczów
  types/                  typy danych i odpowiedzi API
```

Nowe widoki dodawaj do `views/` i rejestruj w `router/index.ts`. Po stronie serwera nic nie trzeba
dopisywać: każde nawigowanie przeglądarki (GET z `Accept: text/html`) dostaje `index.html`, a nieznane
adresy pokazuje trasa `not-found`. Wyjątek to adresy należące do serwera (pliki, pobieranie, `/api/`,
`/assets/`, `/watch/`; wzorzec `SERVER_OWNED` w `app/frontend_shell.py`), więc trasa Vue nie może
kończyć się na `/download`, `/file`, `/stream`, `/pdf` ani `/zip`.
Widoki wymagające sesji umieszczaj jako dzieci `MainLayout`.
Podczas pobierania danych widoki korzystają ze wspólnego komponentu
`components/common/LoadingSkeleton.vue`. Dobierz wariant do układu widoku.
Logowanie Vue ma adres `/auth/login`, lista meczów `/matches`, a szczegóły `/matches/:id`.
Biblioteka klipów ma adres `/clips`, a szczegóły `/clips/:id`.
Analiza nagrania ma adres `/recordings/:id`, a zestawy szkoleniowe `/training-sets`.
Dotychczasowe polskie adresy przekierowują do nowych tras z zachowaniem filtrów i fragmentu URL.
Vue Router używa historii przeglądarki; filtry i strona listy są w query string.
Gdy adres widoku pokrywa się z endpointem FastAPI, żądania dokumentu HTML
otwierają Vue, a żądania API (`Accept: application/json`) trafiają do FastAPI.
`tests/test_spa_fallback.py` czyta `router/index.ts` i sprawdza, że każda trasa dostaje powłokę.
Ochrona tras w przeglądarce uzupełnia uprawnienia sprawdzane przez backend.

## Uruchomienie lokalne

Najprościej uruchomić całość w Docker Desktop, z katalogu głównego repozytorium:

```powershell
docker compose -f compose.yaml -f compose.frontend.yaml up -d --build
```

Nowy frontend: **http://127.0.0.1:5173**. Dotychczasowy interfejs:
**http://127.0.0.1:8000**. Edycje `frontend/src` są widoczne automatycznie.
Po zmianach zależności lub konfiguracji Vite ponownie wykonaj powyższe polecenie.
Ten wariant nie wymaga Node.js ani Pythona zainstalowanych w Windows.

### Dane demonstracyjne

Do lokalnej bazy Docker można dodać fikcyjne mecze, animowane nagranie MP4, klipy,
grupę, zestaw szkoleniowy, protokół i oceny. Podaj adres istniejącego konta testowego
z rolą sędziego. Polecenie nie uruchamia się automatycznie i nie duplikuje meczu demo.

```powershell
Get-Content -Raw -Encoding utf8 scripts/seed_demo.py | docker compose -f compose.yaml -f compose.frontend.yaml exec -T app python - --referee sedzia@example.test
```

Po zalogowaniu na to konto wyszukaj mecz „Sokoły DEMO – Wilki DEMO” w bibliotece.
Skrypt wypisuje również adresy nagrania i klipów dla użytej bazy.

### Uruchomienie bez kontenera frontendu

Alternatywnie można uruchomić frontend przez Node.js na komputerze:

W katalogu głównym repozytorium uruchom backend:

```powershell
docker compose up -d --build
```

Jeżeli nie masz jeszcze konta, utwórz administratora (polecenie pyta o dane):

```powershell
docker compose run --rm app python -m app.create_admin
```

W drugim terminalu:

```powershell
cd frontend
npm ci --ignore-scripts
npm run dev
```

Otwórz **http://127.0.0.1:5173**. Wymagany Node.js 22.12+ (lub nowsza wersja LTS).
Backend powinien działać na porcie 8000. Jeżeli zmienisz port backendu,
zmień `target` w `vite.config.ts` lub ustaw `FRONTEND_API_TARGET`.

Proxy Vite obsługuje API i dotychczasowe strony na jednym adresie, dzięki czemu
działają ciasteczka sesji, odnośniki i ochrona CSRF. Hasła i tokeny sesji nie są
zapisywane w localStorage. Frontend pobiera token CSRF z API i przesyła go
w nagłówku przy logowaniu oraz wylogowaniu.

## Weryfikacja

W wariancie Docker, z katalogu głównego repozytorium:

```powershell
docker compose -f compose.yaml -f compose.frontend.yaml exec frontend npm run build
```

W wariancie Node.js, z katalogu `frontend/`:

```powershell
npm run build
```

Build sprawdza typy TypeScripta i szablony Vue, a następnie tworzy pliki produkcyjne.
Samo sprawdzenie typów: `npm run typecheck`.

Testy API z katalogu głównego, w środowisku z zależnościami `requirements-dev.txt`:

```text
python -m pytest tests/test_frontend_api.py tests/test_auth.py tests/test_match_list.py
```

## Wdrożenie

Obraz aplikacji zawiera kompilację Vue w `app/frontend_dist` (etap `frontend-build` w `Dockerfile`:
przypięty obraz Node, `npm ci --ignore-scripts`, `npm run build`). Interfejs Vue jest domyślny na każdym
adresie aplikacji, a kompilacja jest wymagana: bez `index.html` w `app/frontend_dist` (lub w katalogu z
`REFCLIPS_FRONTEND_DIST`) serwer nie startuje. Lokalnie zbuduj ją (`npm run build`) i skopiuj `dist/` do
`app/frontend_dist/`. Dodatkowy adres `v2.refclips.pl` opisuje `docs/wdrozenie.md`.

FastAPI serwuje kompilację, trasy Vue oraz API pod tym samym adresem. Powłoka Vue odpowiada tylko na
trasy, które Vue zna; pozostałe adresy (pobrania plików, strony poza aplikacją) obsługuje FastAPI
na tym samym adresie. Adresy, do których prowadzą linki z serwera (`/sets/…`,
`/videos/…`, `/settings/notifications`, `/login`), są przekierowywane na odpowiedniki Vue.
Sesja i ciasteczko CSRF są przypisane do hosta, więc na drugim adresie loguje się osobno.
Publiczne linki, e-maile i digest nadal używają `REFCLIPS_PUBLIC_URL`. Pliki wideo, pobrania i
klient WebSocket korzystają z tych samych adresów serwera.

Dane demonstracyjne (`scripts/seed_demo.py`) wymagają testowego adresu e-mail (np. `@example.test`),
bazy bez prawdziwych meczów i konfiguracji bez `REFCLIPS_PUBLIC_URL`/`REFCLIPS_COOKIE_SECURE`;
inaczej skrypt odmawia, chyba że dodasz `--allow-non-empty-database`.

`npm run preview` służy do samodzielnego podglądu plików kompilacji.

Integracja Quasara korzysta z oficjalnego pluginu Vite:
https://quasar.dev/start/vite-plugin/
