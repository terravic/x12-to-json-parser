from setuptools import setup, find_packages

setup(
    name="x12-to-json-parser",
    version="1.0.0",
    description="EDI X12 (5010) to structured JSON parser with HL7 C-CDA XML clinical payload extraction.",
    author="Healthcare Interoperability Engineering",
    license="Apache-2.0",
    packages=find_packages(include=["x12_parser", "x12_parser.*"]),
    package_data={
        "x12_parser.api": ["openapi.json", "openapi.yaml"],
        "x12_parser.manifests": ["*.json"],
        "x12_parser.ui": ["*.html"],
    },
    python_requires=">=3.8",
    entry_points={
        "console_scripts": [
            "x12-parser=x12_parser.cli:main",
            "x12-server=x12_parser.api.server:main",
        ],
    },
    classifiers=[
        "Programming Language :: Python :: 3",
        "License :: OSI Approved :: Apache Software License",
        "Topic :: Scientific/Engineering :: Medical Science Apps.",
        "Topic :: Software Development :: Libraries :: Python Modules",
    ],
)
