# Demo Shop: wymagania biznesowe

Sklep internetowy z gadżetami firmowymi. Dokument jest źródłem oczekiwanych zachowań dla testów.

## Role

- **Klient**: przegląda produkty, kupuje, widzi swoje zamówienia.
- **Administrator**: widzi wszystkie zamówienia i może je anulować.
- Gość (niezalogowany) widzi tylko listę produktów; próba dodania do koszyka prowadzi do logowania.

## US-1 Logowanie

- Logowanie e-mailem i hasłem. Błędne dane: komunikat „Nieprawidłowy e-mail lub hasło.”, bez
  wskazywania, które pole jest błędne.
- Po zalogowaniu użytkownik wraca na stronę, z której został przekierowany do logowania.

## US-2 Koszyk

- Dodanie produktu zwiększa jego ilość w koszyku o 1.
- Ilość pozycji: od 1 do 10 sztuk. Wartości spoza zakresu są odrzucane z komunikatem.
- Usunięcie ostatniej pozycji opróżnia koszyk (również z rabatów).

## US-3 Kody rabatowe

- Kod `RABAT10` obniża wartość produktów o 10%.
- Kod można zastosować **tylko raz** na zamówienie; ponowne użycie nie zmienia kwoty.
- Nieznany kod: komunikat „Nieprawidłowy kod rabatowy.”.

## US-4 Zamówienie

- Wymagane: imię i nazwisko, ulica, kod pocztowy w formacie `00-000`, miasto, sposób dostawy,
  akceptacja regulaminu. Błędy są pokazywane przy polach, a wpisane dane zostają w formularzu.
- Dostawa: kurier 15,00 zł, paczkomat 9,99 zł, odbiór osobisty 0 zł.
- **Darmowa dostawa kurierem od 200,00 zł** wartości produktów (po rabacie), włącznie z kwotą 200,00 zł.
- Po złożeniu zamówienia klient widzi potwierdzenie z numerem, kosztem dostawy i sumą, a koszyk
  jest pusty.
- Kody pocztowe w innym formacie (np. `00000`, `0-0000`) są odrzucane.

## US-5 Moje zamówienia

- Klient widzi wyłącznie swoje zamówienia. Cudze zamówienie (np. zmiana numeru w adresie) daje
  „Nie ma takiego zamówienia.”.

## US-6 Panel administratora

- Lista wszystkich zamówień z klientem, kwotą i statusem.
- Zamówienie w statusie „Nowe” można anulować; status zmienia się na „Anulowane”.
- Klient nie ma dostępu do panelu (komunikat „Ta strona jest tylko dla administratora.”).

## US-7 Potwierdzenia zamówienia

- Po złożeniu zamówienia klient dostaje e-mail „Potwierdzenie zamówienia nr <numer>” z listą
  produktów, sposobem i kosztem dostawy oraz kwotą „Razem” **z kosztem dostawy** (tą samą co na
  stronie zamówienia).
- Na stronie zamówienia jest link „Pobierz potwierdzenie (CSV)”. Plik zawiera pozycje (produkt,
  ilość, cena, wartość), wiersz dostawy i wiersz „Razem” z tymi samymi kwotami co strona zamówienia.
- Potwierdzenie CSV może pobrać tylko właściciel zamówienia i administrator.

## US-8 Dostępność

- Sklep spełnia WCAG 2.1 na poziomie AA: każde pole formularza ma etykietę, a każdy przycisk i
  obraz niosący informację ma nazwę dostępną dla czytników ekranu (również przyciski z samą ikoną).
- Cały proces zakupu (koszyk, zamówienie) da się przejść samą klawiaturą.

## US-9 Wersja mobilna

- Sklep działa na telefonach od szerokości ekranu 360 px: strony mieszczą się w szerokości ekranu,
  bez przewijania w poziomie.
- Na telefonie da się przejść cały proces zakupu, w tym kliknąć „Zamawiam i płacę”.
