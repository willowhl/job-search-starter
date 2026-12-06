"""Read reviewer-recorded authorization evidence without inferring from keywords."""


def legacy_sponsorship_exclusion(value):
    return (value or "").casefold().strip().replace("–", "-").replace("—", "-") == "excluded - no sponsorship"


def stem_opt_block(row):
    """A terminal Track A decision requires a reviewed quote and its official source."""
    if (
        row.get("stem_opt_screen") == "BLOCKED"
        and (row.get("stem_opt_block_quote") or "").strip()
        and (row.get("stem_opt_block_source") or "").strip()
    ):
        return row["stem_opt_block_quote"]
    return ""
