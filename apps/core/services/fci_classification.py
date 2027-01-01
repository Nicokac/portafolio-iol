"""Clasificacion explicita de FCI: cuales son liquidez y cuales son inversion."""

# Fondos que se leen como cash management aunque el catalogo no lo indique.
CASH_MANAGEMENT_FCI_SYMBOLS = frozenset({"PRPEDOB"})

# Fondos definidos como inversion por el usuario. Prevalecen sobre cualquier heuristica.
INVESTMENT_FCI_SYMBOLS = frozenset({"ADBAICA", "IOLPORA", "IOLDOLD"})
