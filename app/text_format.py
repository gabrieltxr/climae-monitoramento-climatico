"""Números nos textos exibidos ao usuário, no formato brasileiro (vírgula decimal)."""


def br(value: float, decimals: int | None = 1) -> str:
    """br(36.25) -> '36,3'; br(27.4, 0) -> '27'; br(25.0, None) -> '25' e br(25.5, None) -> '25,5'."""
    if decimals is None:
        decimals = 0 if float(value).is_integer() else 1
    return f"{value:.{decimals}f}".replace(".", ",")
