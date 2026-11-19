"""Read-only Direct v5/v501 checks: account limits, existing campaigns and the UnifiedCampaign fields we rely on."""

from ._common import direct, dump, show

clients = direct(
    "clients",
    "get",
    {"FieldNames": ["Login", "Currency", "ClientInfo", "Restrictions", "Settings", "Grants"]},
)
dump("clients_get", clients)
show("Clients.get: restrictions (KEYWORDS_TOTAL_PER_ADGROUP etc.)", clients, 4000)

campaigns = direct(
    "campaigns",
    "get",
    {
        "SelectionCriteria": {},
        "FieldNames": ["Id", "Name", "Type", "State", "Status", "StatusPayment", "Funds", "StartDate", "EndDate"],
        "UnifiedCampaignFieldNames": [
            "BiddingStrategy",
            "Settings",
            "PriorityGoals",
            "PackageBiddingStrategy",
            "NegativeKeywordSharedSetIds",
            "TrackingParams",
            "CounterIds",
        ],
    },
    version="v501",
)
dump("campaigns_get", campaigns)
show("Campaigns.get (v501): existing campaigns with UnifiedCampaign fields", campaigns, 6000)
