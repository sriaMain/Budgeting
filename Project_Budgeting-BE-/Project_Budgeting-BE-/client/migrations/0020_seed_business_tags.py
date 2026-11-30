"""
Seeds the client tag list with a complete set of business types / industries, so the onboarding
form's Tags section offers them out of the box ("Other" still adds anything missing).

Only names that don't exist yet (case-insensitive) are added; existing tags are left untouched.
Reverse is a no-op: the tags may already be assigned to clients.
"""
from django.db import migrations

BUSINESS_TAGS = (
    "Accounting & Audit",
    "Advertising & Marketing",
    "Aerospace & Defence",
    "Agriculture & Farming",
    "Airlines & Aviation",
    "Animation & VFX",
    "Apparel & Fashion",
    "Architecture & Interior Design",
    "Artificial Intelligence & Data",
    "Automotive",
    "Banking",
    "Beauty & Personal Care",
    "Biotechnology",
    "BPO & Customer Support",
    "Broadcasting",
    "Building Materials & Cement",
    "Chemicals",
    "Cloud & Hosting",
    "Construction & Infrastructure",
    "Consulting",
    "Consumer Electronics",
    "Consumer Goods (FMCG)",
    "Cybersecurity",
    "Dairy & Food Processing",
    "Design & Creative Services",
    "E-commerce",
    "Education & E-learning",
    "Electrical & Electronics Manufacturing",
    "Energy & Utilities",
    "Engineering Services",
    "Entertainment",
    "Environmental Services",
    "Events & Exhibitions",
    "Facilities Management",
    "Film & Video Production",
    "Financial Services",
    "Fintech",
    "Food & Beverages",
    "Furniture & Home Decor",
    "Gaming",
    "Government & Public Sector",
    "Healthcare & Hospitals",
    "Hospitality & Hotels",
    "Human Resources & Staffing",
    "Import & Export",
    "Industrial Automation",
    "Information Technology",
    "Insurance",
    "Investment & Asset Management",
    "IT Hardware & Networking",
    "IT Services & Outsourcing",
    "Jewellery & Gems",
    "Legal Services",
    "Logistics & Supply Chain",
    "Manufacturing",
    "Maritime & Shipping",
    "Market Research",
    "Media & Publishing",
    "Medical Devices",
    "Mining & Metals",
    "Music & Audio",
    "Non-profit & NGO",
    "Oil & Gas",
    "Packaging",
    "Paper & Printing",
    "Pharmaceuticals",
    "Plastics & Rubber",
    "Real Estate",
    "Renewable Energy",
    "Research & Development",
    "Restaurants & Food Service",
    "Retail",
    "Security Services",
    "Semiconductors",
    "Software & SaaS",
    "Sports & Fitness",
    "Telecommunications",
    "Textiles",
    "Trading & Distribution",
    "Transportation",
    "Travel & Tourism",
    "Water & Waste Management",
    "Wholesale",
)


def seed_tags(apps, schema_editor):
    CompanyTag = apps.get_model("client", "CompanyTag")
    existing = {name.strip().lower() for name in CompanyTag.objects.values_list("name", flat=True)}
    CompanyTag.objects.bulk_create(
        CompanyTag(name=name) for name in BUSINESS_TAGS if name.lower() not in existing
    )


class Migration(migrations.Migration):

    dependencies = [
        ("client", "0019_poc_optional_fields"),
    ]

    operations = [
        migrations.RunPython(seed_tags, migrations.RunPython.noop),
    ]
