# Trying the counter app

    uv run python -m tools.trial.server

starts a complete medoRa on this computer: database, API, a login page without passwords, and an invented shop with twelve medicines. Docker must
be running. The program prints an address, usually `http://127.0.0.1:8000`. Open the counter app, type this address, sign in as Beena
(pharmacist) or Manu (cashier), choose the shop and a letter.

Everything is gone when the program ends. The counter app keeps its own database, though: to begin again, close the app and move the folder
`%LOCALAPPDATA%\in.medora.counter` away.

It is only for this one computer and only with invented data, because everybody can sign in as everybody.
