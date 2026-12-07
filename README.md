# Farma renderująca Blender – pracownia komputerowa

Aplikacja dzieli renderowanie z Blendera między komputery w sali:

- **animacje** – każde stanowisko renderuje inne klatki, a na końcu komputer nauczyciela
  składa je w film MP4,
- **pojedyncze obrazy** – obraz jest dzielony na kafelki, każde stanowisko renderuje inne,
  a komputer nauczyciela skleja je w gotowy obraz.

## Jak to działa

- **Serwer (komputer nauczyciela)** – `master.py`, panel w przeglądarce pod adresem `http://localhost:8765`.
- **Agent (każde stanowisko, także komputer nauczyciela)** – `agent.py`. Uruchamia się sam przy starcie
  Windows, łączy się z serwerem, pobiera z niego plik `.blend` i renderuje przydzielone klatki.
- Klatki trafiają do wspólnej kolejki. Szybszy komputer sam weźmie ich więcej. Jeśli stanowisko
  się wyłączy, jego klatka po 30 s wraca do kolejki. Klatka, która nie uda się 3 razy, jest oznaczana jako błędna.
- **Blender aktualizuje się sam.** Serwer sprawdza na blender.org najnowszą wersję, pobiera ją raz
  (z kontrolą sumy SHA-256) i rozsyła stanowiskom przez sieć szkolną. Wszystkie komputery renderują
  w tej samej wersji. Zadanie w toku zawsze kończy się w wersji, w której je rozpoczęto.
- **Aplikacja aktualizuje się sama z GitHuba.** Komputer nauczyciela przy starcie i co 3 godziny sprawdza
  repozytorium [KulawiakCKZiU/Renderer-Blender-Farm](https://github.com/KulawiakCKZiU/Renderer-Blender-Farm)
  (gałąź `main`). Nowa wersja instaluje się, gdy farma nic nie renderuje, a serwer uruchamia się ponownie
  w kilka sekund. Stanowiska pobierają nowego agenta z komputera nauczyciela same. Tylko komputer
  nauczyciela łączy się z internetem.

## Instalacja (bez wpisywania poleceń)

### 1. Komputer nauczyciela

1. Zainstaluj Pythona 3 ze strony python.org (zaznacz *Add python.exe to PATH*). Jeśli go nie ma,
   aplikacja zaproponuje instalację sama.
2. Kliknij dwukrotnie **Farma renderujaca.exe** w tym folderze.
3. Przy pierwszym uruchomieniu Windows zapyta o zgodę administratora. Kliknij *Tak*. Aplikacja wtedy:
   - otworzy w zaporze porty 8765 (TCP) i 50506 (UDP), tylko dla sieci lokalnej,
   - utworzy na pulpicie skrót **„Farma renderujaca”**,
   - zainstaluje agenta na tym komputerze, żeby też renderował, sklejał obrazy i składał filmy.
4. Panel otworzy się w przeglądarce. Serwer działa w tle, a jego ikona jest w zasobniku przy zegarze:
   - dwuklik otwiera panel,
   - prawy przycisk pokazuje menu z opcjami *Otwórz folder z renderami*, *Pokaż dziennik serwera* i *Zakończ*.

Później wystarczy skrót z pulpitu. Ponowne uruchomienie, gdy farma już działa, tylko otwiera panel.

### 2. Stanowiska uczniów

**Przez sieć (bez pendrive'a):**

1. W panelu, w sekcji **„Ustawienia i instalacja → Dodawanie stanowisk”**, kliknij **Włącz pobieranie na 30 minut**.
   Panel pokaże adres tego komputera, np. `http://192.168.10.39:8765`.
2. Na komputerze ucznia wpisz ten adres w przeglądarce. Kliknij **Pobierz instalator stanowiska** i uruchom pobrany plik.
   - Jeśli przeglądarka ostrzeże, że plik jest rzadko pobierany, wybierz *Zachowaj*.
   - Gdy Windows zapyta o zgodę, kliknij *Tak*.
   - Jeśli pojawi się „System Windows ochronił komputer”, kliknij *Więcej informacji → Uruchom mimo to*.
3. Po skończeniu kliknij *Wyłącz pobieranie* albo poczekaj, aż wyłączy się samo.
   Instalator zawiera hasło farmy, dlatego jest dostępny tylko wtedy, gdy na to pozwolisz.

**Przez pendrive:**

1. W panelu kliknij **Utwórz instalator stanowiska**. Otworzy się folder z plikiem **Instalator stanowiska.exe**.
2. Skopiuj go na pendrive.
3. Na każdym stanowisku kliknij go dwukrotnie i zgódź się na zmiany (*Tak*).

**Co robi instalator:**

- sam znajduje komputer nauczyciela,
- w razie potrzeby doinstalowuje Pythona: pobiera go z komputera nauczyciela, który raz ściąga instalator
  z python.org, i uruchamia tylko instalator z ważnym podpisem Python Software Foundation,
- instaluje agenta, który uruchamia się przy starcie Windows i nie usypia komputera podczas renderowania.

Stanowisko pojawi się w panelu po kilku sekundach. Blender pobierze się sam z komputera nauczyciela.
Kliknij ✎, aby nadać stanowisku nazwę, np. „Stanowisko 3”.

Instalator wystarczy uruchomić raz. Nowe wersje agenta i Blendera stanowiska pobierają same.
Instalator zawiera hasło (token) farmy, więc nie udostępniaj go poza pracownią.

## Praca z panelem

1. **Stanowiska:** kliknij kafelek, aby go zaznaczyć lub odznaczyć. Są też przyciski *Zaznacz wszystkie*,
   *Odznacz wszystkie* i *Zaznacz włączone*. Odznaczone stanowisko dokończy bieżącą klatkę i nie weźmie kolejnej.
2. **Nowe zadanie:** przeciągnij plik `.blend`. Zakres klatek, silnik i rozdzielczość odczytają się z pliku.
   Wybierz **Animacja** albo **Pojedynczy obraz**, format (PNG/JPEG/EXR/TIFF) i kliknij *Rozpocznij renderowanie*.
3. **Zadania:** postęp, szacowany czas do końca, mapa klatek (kliknij zieloną, aby zobaczyć podgląd),
   *Pobierz ZIP*, *Otwórz folder*, *Anuluj* i *Wznów*.

Gotowe klatki i obrazy leżą w `data\jobs\<zadanie>\frames`.

### Film z animacji

- W formularzu animacji opcja **„Po zakończeniu złóż film MP4”** jest domyślnie włączona. Liczba klatek
  na sekundę odczytuje się z pliku `.blend`, ale można ją zmienić.
- Po wyrenderowaniu wszystkich klatek komputer nauczyciela składa film (H.264, bez dźwięku). Przy zadaniu
  pojawią się przyciski **Odtwórz** i **Pobierz film**. Plik leży w `data\jobs\<zadanie>\video`.
- **Złóż film ponownie** pozwala zmienić liczbę klatek na sekundę bez ponownego renderowania. Działa też
  dla anulowanego zadania lub zadania z błędami: film powstanie z klatek, które są gotowe.
- Tak jak sklejanie obrazu, **wymaga Blendera na komputerze nauczyciela** (zainstaluj tam agenta).
- Przezroczyste tło (PNG z alfą) w filmie staje się czarne. Jeśli obraz ma nieparzystą szerokość lub
  wysokość, film traci 1 px (wymóg formatu H.264).

### Pojedynczy obraz (kafelki)

- **Podział na kafelki:** *Automatycznie* daje ok. 3 kafelki na włączone stanowisko. Dzięki temu szybsze
  komputery biorą więcej, a na końcu nikt długo nie czeka na jeden kafelek. Można też wybrać siatkę ręcznie.
- **Nakładka (domyślnie 16 px):** każdy kafelek jest renderowany z małym zapasem, który przy sklejaniu jest
  odrzucany. Bez tego po odszumianiu widać łączenia. W teście (Cycles z odszumianiem) różnica względem
  zwykłego renderu wynosiła najwyżej kilka odcieni na 255, bez widocznych szwów.
- W panelu obraz składa się na żywo: gotowe kafelki pojawiają się na swoim miejscu, a renderowane są
  podpisane nazwą stanowiska.
- **Sklejanie wymaga Blendera na komputerze nauczyciela**, więc zainstaluj agenta także na nim.
- Kafelki są zapisywane bezstratnie (PNG albo EXR). Wybrany format dotyczy tylko gotowego obrazu.
- Wszystkie stanowiska powinny renderować tym samym urządzeniem. Mieszanie CPU i GPU może dać
  kafelki o lekko innym szumie.

## Aktualizacje aplikacji

- W panelu, w sekcji **Ustawienia i instalacja → Aktualizacje aplikacji farmy**, widać zainstalowaną wersję,
  a przyciski *Sprawdź aktualizacje aplikacji* i *Zainstaluj teraz* działają od ręki.
- Opcję *Instaluj automatycznie* można wyłączyć, np. przed ważną lekcją.
- Aktualizacja podmienia tylko pliki programu. Folder `data` z zadaniami, ustawieniami i paczkami Blendera
  oraz utworzone instalatory stanowisk zostają nietknięte.
- Nowa wersja to po prostu nowy commit w gałęzi `main`. Po zmianie kodu w `launcher\` trzeba ponownie
  skompilować `Farma renderujaca.exe` (`launcher\build.cmd`) i wysłać go razem ze zmianami.
- Jeśli serwer uruchomiono bez aplikacji (`python master.py`), aktualizacja nie instaluje się sama.

## Wskazówki

- **Spakuj zasoby przed wysłaniem:** *Plik → Dane zewnętrzne → Spakuj zasoby*. Bez tego tekstury
  nie trafią na stanowiska.
- Scena musi mieć aktywną kamerę.
- Farma renderuje **pojedyncze klatki (obrazy)**. Jeśli plik ma ustawiony zapis do wideo, zostanie on
  zamieniony na wybrany format obrazu, a film złoży się z klatek na końcu (patrz wyżej).
- Każda klatka to osobne uruchomienie Blendera (ok. 2–3 s narzutu), więc zysk jest największy
  przy klatkach renderujących się dłużej niż kilka sekund.
- Opcja **GPU** przyda się tylko wtedy, gdy stanowiska mają sensowne karty graficzne. Przy słabych
  kartach CPU bywa szybszy.
- Skrypty Pythona zapisane w plikach `.blend` **nie są uruchamiane** (bezpieczeństwo).
- Panel działa tylko z komputera nauczyciela. Stanowiska uwierzytelniają się tokenem
  (zapisanym w `data\settings.json`).

## Rozwiązywanie problemów

| Problem | Co sprawdzić |
|---|---|
| Stanowisko nie pojawia się | `C:\ProgramData\BlenderFarm\agent.log`; czy działa serwer; czy reguła zapory istnieje na komputerze nauczyciela |
| „Brak Blendera” na stanowisku | Panel → Ustawienia: czy paczka Blendera jest pobrana (wymaga internetu na komputerze nauczyciela) |
| Klatki z błędem | `data\jobs\<zadanie>\errors.log` – ostatnie linie z Blendera |
| „Sklejanie nie powiodło się” | Czy na komputerze nauczyciela jest Blender (zainstaluj tam agenta). *Ponów błędne* ponawia samo sklejanie |
| „Port 8765 jest zajęty” przy starcie | Inny program używa tego portu. Zamknij go albo zmień `"port"` w `data\settings.json`. Aplikacja wtedy sama poprawi zaporę, ale trzeba utworzyć nowy instalator i uruchomić go na stanowiskach |
| „Inteligentna kontrola aplikacji zablokowała aplikację” | Windows 11 na tym stanowisku nie uruchamia programów bez płatnego podpisu wydawcy. Na stronie pobierania (adres z panelu) jest sekcja *Windows zablokował instalator?* z poleceniem do wklejenia w Terminalu (administrator). Sam agent działa normalnie, bo Python i Blender mają podpisy |
| Instalator nie znajduje komputera nauczyciela | Czy na komputerze nauczyciela działa aplikacja (ikona w zasobniku); czy oba komputery są w tej samej sieci |
| „Składanie filmu nie powiodło się” | Czy na komputerze nauczyciela jest Blender. *Złóż film ponownie* próbuje jeszcze raz |
| Usunięcie agenta | `Unregister-ScheduledTask BlenderFarmAgent` i usunięcie `C:\ProgramData\BlenderFarm` |

## Pliki

| Plik | Rola |
|---|---|
| `master.py` | serwer nauczyciela (kolejka, wersje Blendera, API) |
| `web/index.html` | panel w przeglądarce |
| `agent.py` | agent stanowiska |
| `render_setup.py` | ustawienia renderu wykonywane wewnątrz Blendera (GPU, wątki, region kafelka) |
| `stitch.py` | sklejanie kafelków w gotowy obraz (uruchamiany w Blenderze na komputerze nauczyciela) |
| `encode_video.py` | składanie klatek w film MP4 (uruchamiany w Blenderze na komputerze nauczyciela) |
| `app_update.py` | aktualizacje aplikacji z GitHuba |
| `farm_common.py` | kod wspólny |
| `install_agent.ps1` | instalator agenta (serwowany przez serwer z adresem i tokenem) |
| `Farma renderujaca.exe` | aplikacja nauczyciela: pierwsza konfiguracja, serwer w tle, ikona w zasobniku. Z dopisanym adresem farmy staje się „Instalatorem stanowiska” |
| `launcher\` | kod źródłowy aplikacji (C#) i `build.cmd` do jej ponownej kompilacji |
