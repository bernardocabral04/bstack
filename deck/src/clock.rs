use time::{OffsetDateTime, UtcDateTime, UtcOffset, format_description::well_known::Rfc3339};

pub(crate) struct Clock {
    at: OffsetDateTime,
    suffix: &'static str,
}

impl Clock {
    pub(crate) fn local(at: UtcDateTime) -> Self {
        let utc = at.to_offset(UtcOffset::UTC);
        // Look up the offset at the event, which may be on the other side of a DST change.
        let offset = UtcOffset::local_offset_at(utc).ok();
        Self::with_offset(utc, offset)
    }

    fn with_offset(utc: OffsetDateTime, offset: Option<UtcOffset>) -> Self {
        match offset.and_then(|value| utc.checked_to_offset(value)) {
            Some(at) => Self { at, suffix: "" },
            None => Self {
                at: utc,
                suffix: " UTC",
            },
        }
    }

    pub(crate) fn time(&self) -> String {
        format!(
            "{:02}:{:02}{}",
            self.at.hour(),
            self.at.minute(),
            self.suffix
        )
    }

    fn date_time(&self) -> String {
        format!(
            "{} {} {} · {}",
            self.at.day(),
            &self.at.month().to_string()[..3],
            self.at.year(),
            self.time()
        )
    }
}

pub(crate) fn timestamp(value: &str) -> Option<String> {
    let at = UtcDateTime::parse(value, &Rfc3339).ok()?;
    Some(Clock::local(at).date_time())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn rolls_over_the_date_and_labels_only_the_utc_fallback() {
        let utc = OffsetDateTime::parse("2026-12-31T18:35:00Z", &Rfc3339).unwrap();
        let local = Clock::with_offset(utc, Some(UtcOffset::from_hms(5, 30, 0).unwrap()));
        assert_eq!(local.time(), "00:05");
        assert_eq!(local.date_time(), "1 Jan 2027 · 00:05");
        assert_eq!(
            Clock::with_offset(utc, None).date_time(),
            "31 Dec 2026 · 18:35 UTC"
        );
        assert_eq!(
            Clock::with_offset(utc, Some(UtcOffset::UTC)).time(),
            "18:35"
        );
        assert_eq!(timestamp("invalid"), None);
    }

    #[cfg(unix)]
    #[test]
    fn azores_uses_the_offset_at_each_event() {
        // Set TZ only in a child so parallel tests keep the host's time zone.
        if std::env::var("TZ").as_deref() != Ok("Atlantic/Azores") {
            let result = std::process::Command::new(std::env::current_exe().unwrap())
                .env("TZ", "Atlantic/Azores")
                .args([
                    "--exact",
                    "clock::tests::azores_uses_the_offset_at_each_event",
                ])
                .status()
                .unwrap();
            assert!(result.success());
            return;
        }
        for (input, expected) in [
            ("2026-01-01T00:05:00Z", "31 Dec 2025 · 23:05"),
            ("2026-03-29T00:59:00Z", "28 Mar 2026 · 23:59"),
            ("2026-03-29T01:00:00Z", "29 Mar 2026 · 01:00"),
            ("2026-07-01T00:05:00Z", "1 Jul 2026 · 00:05"),
            ("2026-10-25T01:00:00Z", "25 Oct 2026 · 00:00"),
        ] {
            assert_eq!(timestamp(input).as_deref(), Some(expected));
        }
    }
}
