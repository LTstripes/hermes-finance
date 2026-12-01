"""Reviewed source-custody identities for narrow legacy reads and recovery."""

LEGACY_CUSTODY_CODE_SHA256 = "4c865275d56ef409d92268ac659b35382d73ec69e40680c3c165cc856e10b16f"
CURRENT_CUSTODY_CODE_SHA256 = "4c23aa29db8a542cff0b81e58d65d67264666c13d434ab97c6fa77c3bd969be4"

PREVIOUS_CUSTODY_CODE_SHA256 = "1ceda4bbf9930dc0a679407446bfb241154bb9f2fca7ef9340876c873c258c00"

# Exact component hashes accepted by v1.28.0 legacy custody recovery, in the
# original structure / parser / proof-module order. Keep these as full tuples;
# independently combining their components would admit unreviewed code states.
V1280_CUSTODY_RECOVERY_CODE_TUPLES = (
    (
        "ed3d954db520b0465e8300fa0fde5d716b050b8c1a8068b65ac2e23783065db3",
        "9db2e897034150eeca66d051632e2ba9f4dd5c755925815bcd42294ce8174f41",
        "575d1632e63fb8678060cf93fd8c9f2ac462706c19e775229923d12e16ebeba3",
    ),
    (
        "ed3d954db520b0465e8300fa0fde5d716b050b8c1a8068b65ac2e23783065db3",
        "9db2e897034150eeca66d051632e2ba9f4dd5c755925815bcd42294ce8174f41",
        "1ceda4bbf9930dc0a679407446bfb241154bb9f2fca7ef9340876c873c258c00",
    ),
    (
        "ed3d954db520b0465e8300fa0fde5d716b050b8c1a8068b65ac2e23783065db3",
        "9db2e897034150eeca66d051632e2ba9f4dd5c755925815bcd42294ce8174f41",
        "4c865275d56ef409d92268ac659b35382d73ec69e40680c3c165cc856e10b16f",
    ),
)
