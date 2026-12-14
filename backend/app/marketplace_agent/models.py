from __future__ import annotations

from datetime import datetime

from sqlalchemy import Column, DateTime, Float, Index, String, Text

from app import db


class MarketplaceAgentListing(db.Base):
    __tablename__ = "marketplace_agent_listings"

    id = Column(String, primary_key=True)
    store = Column(String, nullable=False, index=True)
    status = Column(String, nullable=False, default="draft", index=True)
    shopify_product_id = Column(String, nullable=False, index=True)
    shopify_handle = Column(String, nullable=True)
    product_json = Column(Text, nullable=True)
    title = Column(String, nullable=False)
    price_mad = Column(Float, nullable=False, default=0.0)
    category = Column(String, nullable=False, default="Clothing & Shoes")
    condition = Column(String, nullable=False, default="New")
    location = Column(String, nullable=False, default="Casablanca")
    description = Column(Text, nullable=False, default="")
    images_json = Column(Text, nullable=True)
    tags_json = Column(Text, nullable=True)
    strategy_json = Column(Text, nullable=True)
    target_profile_id = Column(String, nullable=True)
    publish_mode = Column(String, nullable=False, default="assisted")
    chattbase_listing_id = Column(String, nullable=True, index=True)
    fb_listing_id = Column(String, nullable=True)
    fb_listing_url = Column(Text, nullable=True)
    error_json = Column(Text, nullable=True)
    published_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)
    updated_at = Column(DateTime, nullable=False, default=datetime.utcnow)


class MarketplaceAgentEvent(db.Base):
    __tablename__ = "marketplace_agent_events"

    id = Column(String, primary_key=True)
    store = Column(String, nullable=False, index=True)
    event_type = Column(String, nullable=False, index=True)
    payload_json = Column(Text, nullable=True)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)


Index("ix_mp_agent_listings_store_status", MarketplaceAgentListing.store, MarketplaceAgentListing.status)
Index("ix_mp_agent_events_store_created", MarketplaceAgentEvent.store, MarketplaceAgentEvent.created_at)

db.Base.metadata.create_all(db.engine)
