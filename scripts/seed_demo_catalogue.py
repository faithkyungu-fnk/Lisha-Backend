import os
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.engine import make_url

from app import create_app
from app.extensions import db
from app.models import Category, Product, ProductVariant
from app.services.inventory_service import (
    initialize_inventory_balance,
    record_stock_movement,
)

DEMO_REASON = "Initial development demo catalogue seed"

CATEGORIES = [
    ("Seeds", "seeds"),
    ("Fertilizers", "fertilizers"),
    ("Dairy Feed", "dairy-feed"),
    ("Beef Feed", "beef-feed"),
    ("Poultry Feed", "poultry-feed"),
    ("Sheep & Dorper Feed", "sheep-dorper-feed"),
    ("Goat Feed", "goat-feed"),
    ("Animal Health", "animal-health"),
    ("Crop Protection", "crop-protection"),
    ("Farm Equipment", "farm-equipment"),
    ("Hay & Fodder", "hay-fodder"),
]

PRODUCTS = [
    {
        "name": "Hybrid Maize Seeds",
        "category": "Seeds",
        "description": "Quality hybrid maize seeds for reliable crop establishment.",
        "price": "650.00",
        "pack_size": "2",
        "unit": "kg packet",
        "stock": "35",
        "threshold": "10",
        "image": "/images/products/product-1.webp",
    },
    {
        "name": "Vegetable Seeds",
        "category": "Seeds",
        "description": "Vegetable seeds for kitchen gardens and commercial farming.",
        "price": "150.00",
        "pack_size": "1",
        "unit": "packet",
        "stock": "50",
        "threshold": "15",
        "image": "/images/products/product-2.webp",
    },
    {
        "name": "NPK Fertilizer",
        "category": "Fertilizers",
        "description": "Compound fertilizer for balanced crop nutrition.",
        "price": "5500.00",
        "pack_size": "50",
        "unit": "kg bag",
        "stock": "25",
        "threshold": "8",
        "image": "/images/products/product-3.webp",
    },
    {
        "name": "Organic Compost",
        "category": "Fertilizers",
        "description": "Organic compost for improving soil structure and fertility.",
        "price": "800.00",
        "pack_size": "50",
        "unit": "kg bag",
        "stock": "20",
        "threshold": "5",
        "image": "/images/products/product-4.webp",
    },
    {
        "name": "Dairy Meal",
        "category": "Dairy Feed",
        "description": "Supplementary nutrition for dairy cattle.",
        "price": "3200.00",
        "pack_size": "50",
        "unit": "kg bag",
        "stock": "40",
        "threshold": "10",
        "image": "https://norco.com.au/agrisolutions/images/dairy-pellets.jpg",
    },
    {
        "name": "Beef Cattle Feed",
        "category": "Beef Feed",
        "description": "Supplementary feed to support beef cattle nutrition.",
        "price": "2800.00",
        "pack_size": "50",
        "unit": "kg bag",
        "stock": "25",
        "threshold": "7",
        "image": "/images/products/product-6.webp",
    },
    {
        "name": "Poultry Feed",
        "category": "Poultry Feed",
        "description": "Nutritious poultry feed for growth and egg production.",
        "price": "3300.00",
        "pack_size": "50",
        "unit": "kg bag",
        "stock": "60",
        "threshold": "15",
        "image": "/images/products/product-7.webp",
    },
    {
        "name": "Sheep & Dorper Feed",
        "category": "Sheep & Dorper Feed",
        "description": "Supplementary nutrition for sheep and Dorper breeds.",
        "price": "3000.00",
        "pack_size": "50",
        "unit": "kg bag",
        "stock": "20",
        "threshold": "6",
        "image": (
            "https://cdn-ilbcpnf.nitrocdn.com/wSTZtBDAFAkUiRjVAimsGXDeqyweOofJ/"
            "assets/images/optimized/rev-e97c853/kentfeeds.com/wp-content/"
            "uploads/KBS-HomeFresh-Shepherd16_50_B577_J3806_1500x1500.jpg"
        ),
    },
    {
        "name": "Goat Feed",
        "category": "Goat Feed",
        "description": "Supplementary pellets for balanced goat nutrition.",
        "price": "3200.00",
        "pack_size": "50",
        "unit": "kg bag",
        "stock": "18",
        "threshold": "5",
        "image": "/images/products/product-9.webp",
    },
    {
        "name": "Livestock Vitamins",
        "category": "Animal Health",
        "description": "Vitamin supplements for livestock health and nutrition.",
        "price": "1200.00",
        "pack_size": "1",
        "unit": "litre bottle",
        "stock": "30",
        "threshold": "8",
        "image": "https://www.jsvetpharma.com/data/watermark/20240408/6613a9aea53b8.jpg",
    },
    {
        "name": "Crop Protection Spray",
        "category": "Crop Protection",
        "description": "Crop protection solution for managing agricultural pests.",
        "price": "850.00",
        "pack_size": "1",
        "unit": "litre bottle",
        "stock": "20",
        "threshold": "5",
        "image": "/images/products/product-11.webp",
    },
    {
        "name": "Knapsack Sprayer",
        "category": "Farm Equipment",
        "description": "Backpack sprayer for applying farm treatments.",
        "price": "2800.00",
        "pack_size": "16",
        "unit": "litre unit",
        "stock": "12",
        "threshold": "3",
        "image": "/images/products/product-12.webp",
    },
    {
        "name": "Garden Hoe",
        "category": "Farm Equipment",
        "description": "Durable hand tool for cultivation and general farm work.",
        "price": "650.00",
        "pack_size": "1",
        "unit": "piece",
        "stock": "25",
        "threshold": "5",
        "image": "/images/products/product-13.webp",
    },
    {
        "name": "Hay & Dry Fodder",
        "category": "Hay & Fodder",
        "description": "Dry fodder for supplementary livestock feeding.",
        "price": "450.00",
        "pack_size": "1",
        "unit": "bale",
        "stock": "40",
        "threshold": "10",
        "image": "/images/products/product-14.webp",
    },
]


def verify_development_database(app):
    url = make_url(app.config["SQLALCHEMY_DATABASE_URI"])

    is_local = url.host in {"localhost", "127.0.0.1", "::1"}
    is_confirmed_neon = (
        os.getenv("ALLOW_NEON_SEED") == "1"
        and bool(url.host)
        and url.host.endswith(".neon.tech")
    )

    if (
        not url.drivername.startswith("postgresql")
        or url.database != "lisha_db"
        or not (is_local or is_confirmed_neon)
    ):
        raise RuntimeError(
            "Refusing to seed: only local PostgreSQL or explicitly "
            "confirmed Neon database 'lisha_db' is allowed."
        )


def seed_catalogue():
    app = create_app()

    with app.app_context():
        verify_development_database(app)

        created_categories = 0
        created_products = 0
        created_variants = 0
        skipped_products = 0

        try:
            category_map = {}

            for name, slug in CATEGORIES:
                category = db.session.execute(
                    select(Category).where(Category.slug == slug)
                ).scalar_one_or_none()

                if category is None:
                    category = Category(name=name, slug=slug)
                    db.session.add(category)
                    db.session.flush()
                    created_categories += 1

                category_map[name] = category

            for index, item in enumerate(PRODUCTS, start=1):
                category = category_map[item["category"]]

                existing_product = db.session.execute(
                    select(Product).where(
                        Product.category_id == category.id,
                        Product.name == item["name"],
                    )
                ).scalar_one_or_none()

                if existing_product is not None:
                    print(f"Skipped existing product: {item['name']}")
                    skipped_products += 1
                    continue

                product = Product(
                    category_id=category.id,
                    name=item["name"],
                    description=item["description"],
                    image_url=item["image"],
                )
                db.session.add(product)
                db.session.flush()
                created_products += 1

                variant = ProductVariant(
                    product_id=product.id,
                    sku=f"DEMO-LISHA-{index:03d}",
                    pack_size=Decimal(item["pack_size"]),
                    unit=item["unit"],
                    selling_price=Decimal(item["price"]),
                    currency="KES",
                )
                db.session.add(variant)
                db.session.flush()
                created_variants += 1

                initialize_inventory_balance(
                    variant.id,
                    low_stock_threshold=Decimal(item["threshold"]),
                )

                record_stock_movement(
                    variant.id,
                    "RECEIPT",
                    Decimal(item["stock"]),
                    DEMO_REASON,
                )

            db.session.commit()

        except Exception:
            db.session.rollback()
            raise

        print("\nDemo catalogue seed completed.")
        print(f"Categories created: {created_categories}")
        print(f"Products created: {created_products}")
        print(f"Variants created: {created_variants}")
        print(f"Existing products skipped: {skipped_products}")
        print("All inserted prices and stock quantities are DEMO data.")


if __name__ == "__main__":
    seed_catalogue()
