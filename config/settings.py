
# DUSTFLOW
# Project Configuration

BOT_NAME = "DustFlow"

TOKEN_NAME = "Dust"
TOKEN_SYMBOL = "DUST"

# Blockchain configuration
BLOCKCHAIN = "TON"

# Verified DUST token master address
TOKEN_MASTER_ADDRESS = (
    "EQBlqsm144Dq6SjbPI4jjZvA1hqTIP3CvHovbIfW_t-SCALE"
)

# Mining configuration
STARTING_LEVEL = 1
MAX_LEVEL = 200

# Mining system
BASE_MINING_RATE = 5.0  # DUST per hour at Level 1
MINING_CYCLE_HOURS = 24

# Mining multipliers by upgrade level
MINING_MULTIPLIERS = {
    1: 1.0,
    2: 1.1,
    3: 1.2,
    4: 1.3,
    5: 1.45,
    6: 1.6,
    7: 1.75,
    8: 1.9,
    9: 2.1,
    10: 2.3,
    15: 3.0,
    20: 4.0,
    25: 5.0,
    30: 6.5,
    40: 8.0,
    50: 10.0,
    60: 12.0,
    70: 14.0,
    80: 16.0,
    90: 18.0,
    100: 20.0,
    110: 22.0,
    120: 25.0,
    130: 27.5,
    140: 30.0,
    150: 32.5,
    160: 35.0,
    170: 37.5,
    180: 40.0,
    190: 45.0,
    200: 50.0,
}

STARTING_BALANCE = 0.0
STARTING_MINING_SPEED = 5.0  # DUST per hour

# Upgrade configuration
FREE_LEVEL = 1

# Supported upgrade payment assets
UPGRADE_PAYMENT_ASSETS = ("TON", "DUST")

# Withdrawal configuration
MINIMUM_WITHDRAWAL_LEVEL = 20

# Referral configuration
REFERRAL_PERCENTAGE = 20

# ========================================
# DUSTFLOW — TON CONFIGURATION
# ========================================

TON_NETWORK = "testnet"

TON_TREASURY_ADDRESS = (
    "UQAqkOjP11qGC2tXGlRnIzPJB6WWjhMTiOQYFYoSftw2NYYC"
)

DUST_TOKEN_MASTER = (
    "EQBlqsm144Dq6SjbPI4jjZvA1hqTIP3CvHovbIfW_t-SCALE"
)