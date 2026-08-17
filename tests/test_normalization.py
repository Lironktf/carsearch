from carsearch.models import BodyStyle, Drivetrain, FuelType, SellerType, Transmission
from carsearch.normalization.normalize import (
    clean_text,
    description_hash,
    infer_generation,
    norm_body,
    norm_drivetrain,
    norm_fuel,
    norm_make,
    norm_phone,
    norm_postal,
    norm_province,
    norm_seller_type,
    norm_transmission,
    parse_int,
    parse_price,
)


def test_clean_text_strips_html_and_keeps_lines():
    s = "Line one<br />Line <strong>two</strong> &amp; three<br/><br/>Four"
    assert clean_text(s) == "Line one\nLine two & three\nFour"
    assert clean_text(None) is None
    assert clean_text("   ") is None


def test_transmission_mapping():
    assert norm_transmission("Manual") == Transmission.MANUAL
    assert norm_transmission("6-speed manual") == Transmission.MANUAL
    assert norm_transmission("Automatic") == Transmission.AUTOMATIC
    assert norm_transmission("CVT") == Transmission.CVT
    assert norm_transmission("DSG dual clutch") == Transmission.DCT
    assert norm_transmission(None) == Transmission.UNKNOWN
    assert norm_transmission("M") == Transmission.MANUAL


def test_drivetrain_fuel_body_seller():
    assert norm_drivetrain("All Wheel Drive") == Drivetrain.AWD
    assert norm_drivetrain("4x4") == Drivetrain.FOUR_WD
    assert norm_drivetrain("Rear Wheel Drive") == Drivetrain.RWD
    assert norm_drivetrain("FWD") == Drivetrain.FWD
    assert norm_fuel("Gasoline") == FuelType.GASOLINE
    assert norm_fuel("Gas/Electric Hybrid") == FuelType.HYBRID
    assert norm_fuel("Diesel") == FuelType.DIESEL
    assert norm_fuel("Electric") == FuelType.ELECTRIC
    assert norm_body("Sedan") == BodyStyle.SEDAN
    assert norm_body("Coupe") == BodyStyle.COUPE
    assert norm_body("Sport Utility") == BodyStyle.SUV
    assert norm_body("Pick-up Truck") == BodyStyle.PICKUP
    assert norm_seller_type("PrivateSeller") == SellerType.PRIVATE
    assert norm_seller_type("Dealer") == SellerType.DEALER


def test_province_postal_phone_make():
    assert norm_province("Ontario") == "ON"
    assert norm_province("qc") == "QC"
    assert norm_province("Nowhere") is None
    assert norm_postal("m5v3l9") == "M5V 3L9"
    assert norm_postal("L4G 4A2") == "L4G 4A2"
    assert norm_phone("+1 - 6479663597") == "6479663597"
    assert norm_phone("437-837-2951") == "4378372951"
    assert norm_make("mercedes benz") == "Mercedes-Benz"
    assert norm_make("BMW") == "BMW"
    assert norm_make("vw") == "Volkswagen"


def test_parse_numbers():
    assert parse_int("195,000 km") == 195000
    assert parse_int(None) is None
    assert parse_price("$ 52,125") == 52125.0
    assert parse_price("0") is None


def test_generation_inference():
    assert infer_generation("BMW", "3 Series", 2009) == "E90"
    assert infer_generation("BMW", "3 Series", 2004) == "E46"
    assert infer_generation("BMW", "3 Series", 1995) == "E36"
    assert infer_generation("BMW", "3 Series", 2015) == "F30"
    assert infer_generation("Audi", "TT", 2002) == "8N (Mk1)"
    assert infer_generation("Mazda", "MX-5", 1995) == "NA"
    assert infer_generation("Volkswagen", "Golf", 2012) == "Mk6"
    assert infer_generation("Subaru", "WRX", 2006) == "GD/GG"
    assert infer_generation("Subaru", "Impreza", 2011, trim="WRX") == "GR/GV/GE"
    assert infer_generation("Toyota", "Corolla", 2010) is None
    assert infer_generation(None, "3 Series", 2009) is None


def test_description_hash_stable_under_formatting():
    assert description_hash("Hello,  WORLD!") == description_hash("hello world")
    assert description_hash(None) is None
