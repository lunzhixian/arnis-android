//! HTTPS roots for the Android build.
//!
//! reqwest's rustls backend verifies certificates through
//! `rustls-platform-verifier`, whose Android path calls into the JVM class
//! `org.rustls.platformverifier.CertificateVerifier`. That class only exists
//! when the app ships the Kotlin component from the crate's Gradle
//! instructions; this project does not, so on a phone every request failed at
//! the certificate step with "class not found", even though the WebView (and
//! its 高德 tiles) loaded fine.
//!
//! The helpers below hand reqwest a copy of the Mozilla root store embedded in
//! the binary, which is what `tls_certs_only` turns into rustls-webpki
//! verification entirely inside the process. The desktop builds keep the
//! default platform verification; the wrapper is the identity there.

#[cfg(target_os = "android")]
const ROOTS_PEM: &str = include_str!("android-roots.pem");

#[cfg(target_os = "android")]
fn roots() -> Vec<reqwest::Certificate> {
    use std::sync::OnceLock;
    static CACHE: OnceLock<Vec<reqwest::Certificate>> = OnceLock::new();
    CACHE
        .get_or_init(|| {
            let mut out = Vec::new();
            let mut rest = ROOTS_PEM;
            while let Some(start) = rest.find("-----BEGIN CERTIFICATE-----") {
                let tail = &rest[start..];
                let Some(end_rel) = tail.find("-----END CERTIFICATE-----") else {
                    break;
                };
                let end = end_rel + "-----END CERTIFICATE-----".len();
                if let Ok(cert) = reqwest::Certificate::from_pem(tail[..end].as_bytes()) {
                    out.push(cert);
                }
                rest = &tail[end..];
            }
            out
        })
        .clone()
}

/// Blocking client builder with a verifier that does not need the JVM.
pub fn blocking_builder(
    builder: reqwest::blocking::ClientBuilder,
) -> reqwest::blocking::ClientBuilder {
    #[cfg(target_os = "android")]
    {
        builder.tls_certs_only(roots())
    }
    #[cfg(not(target_os = "android"))]
    {
        builder
    }
}
