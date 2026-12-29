---
myst:
  html_meta:
    description: "Reference list of instrument manuals and datasheets used with PICA — Keithley 6221, 2182, 2400, 6517B, Keysight E4980A, Lakeshore 350/340, Novocontrol Alpha-AN, SR830, plus PyMeasure and PyVISA documentation."
    keywords: "instrument manuals, Keithley reference manual, Keysight E4980A manual, Lakeshore 350 manual, SCPI programming reference"
---

# Instrument Manuals and Reference Documents

## **Keithley Instruments (Tektronix)**

* **Model 6517B Electrometer User's Manual**
    * **Creator:** Keithley Instruments, LLC (A Tektronix Company)
    * **Date:** August 2022
    * **Version/Reference:** Document Number 6517B-900-01 Rev. B
    * **Link:** [PDF, tek.com](https://download.tek.com/manual/6517B-900-01B_August_2022_User.pdf)
    * *Note: This is the primary user manual for the 6517B Electrometer.*

* **Model 6517B Electrometer Reference Manual**
    * **Creator:** Keithley Instruments, LLC (A Tektronix Company)
    * **Date:** August 2022
    * **Version/Reference:** Document Number 6517B-901-01 Rev. E
    * **Link:** [PDF, tek.com](https://download.tek.com/manual/6517B-901-01E_Aug_2022_Ref.pdf)
    * *Note: Provides deeper technical reference and command details for the 6517B.*

* **Model 2182/2182A Nanovoltmeter User's Manual**
    * **Creator:** Keithley Instruments
    * **Date:** May 2017
    * **Version/Reference:** Document Number 2182A-900-01 Rev. B
    * **Link:** [PDF, tek.com](https://download.tek.com/manual/2182A-900-01_May_2017.pdf)

* **Series 2400 SourceMeter User's Manual**
    * **Creator:** Keithley Instruments, Inc.
    * **Date:** September 2011
    * **Version/Reference:** Document Number 2400S-900-01 Rev. K
    * **Link:** [PDF, tek.com](https://download.tek.com/manual/2400S-900-01_K-Sep2011_User.pdf)
    * *Note: Includes the SCPI command reference (Section 18).*

* **Model 6220 / 6221 AC and DC Current Source Reference Manual**
    * **Creator:** Keithley Instruments, Inc.
    * **Date:** October 2008
    * **Version/Reference:** Document Number 622x-901-01 Rev. C
    * **Link:** [PDF, tek.com](https://download.tek.com/manual/622x-901-01%20%28C%20-%20Oct%202008%29%28Ref%29.pdf)

* **Low Level Measurements Handbook**
    * **Creator:** Keithley Instruments (A Tektronix Company)
    * **Edition:** 7th Edition
    * **Subject:** Precision DC Current, Voltage, and Resistance Measurements.
    * **Link:** [PDF, tek.com](https://download.tek.com/document/LowLevelHandbook_7Ed.pdf)

## **Lake Shore Cryotronics**

* **Model 340 Temperature Controller User's Manual**
    * **Creator:** Lake Shore Cryotronics, Inc.
    * **Date:** 14 May 2009
    * **Version/Reference:** Rev. 3.3 (Part Number 119-011)
    * **Link:** [PDF, lakeshore.com](https://www.lakeshore.com/docs/default-source/product-downloads/340_manual.pdf)

* **Model 350 Temperature Controller User's Manual**
    * **Creator:** Lake Shore Cryotronics, Inc.
    * **Date:** 25 July 2017
    * **Version/Reference:** Rev. 1.6 (Part Number 119-057)
    * **Link:** [Model 350 downloads, lakeshore.com](https://www.lakeshore.com/products/categories/downloads/temperature-products/cryogenic-temperature-controllers/model-350-cryogenic-temperature-controller)

## **PyMeasure Software**

* **PyMeasure Documentation**
    * **Creator:** PyMeasure Developers
    * **Link:** [https://pymeasure.readthedocs.io/](https://pymeasure.readthedocs.io/)
    * **Version Note:** PICA installs PyMeasure 0.15.0 and is also tested with 0.10.0; 0.16.0 changed the Keithley 6517B and 2400 drivers.

* **Keithley 2400 SourceMeter (PyMeasure API)**
    * **Creator:** PyMeasure Developers
    * **Type:** API Reference / Example excerpt
    * **Context:** Contains class documentation for `pymeasure.instruments.keithley.Keithley2400`.
    * **Link:** [PyMeasure Keithley 2400](https://pymeasure.readthedocs.io/en/latest/api/instruments/keithley/keithley2400.html)

## **PyVISA Software**

* **PyVISA Documentation**
    * **Creator:** PyVISA Developers
    * **Link:** [https://pyvisa.readthedocs.io/](https://pyvisa.readthedocs.io/)
    * **Contents:** Covers installation, architecture, backends, communication and API references.
    * **Version Note:** PICA requires PyVISA >= 1.12.0. On Linux PICA uses the pyvisa-py backend: [https://pyvisa.readthedocs.io/projects/pyvisa-py/](https://pyvisa.readthedocs.io/projects/pyvisa-py/)

## **Keysight Technologies**

* **E4980A Precision LCR Meter 20 Hz to 2 MHz, E4980AL Precision LCR Meter 20 Hz to 300 kHz/500 kHz/1 MHz – Data Sheet**
    * **Creator:** Keysight Technologies
    * **Type:** Data Sheet
    * **Date:** October 2017
    * **Version/Reference:** 5989-4435EN
    * **Link:** [E4980A support page, keysight.com](https://www.keysight.com/us/en/support/E4980A/precision-lcr-meter-20-hz-2-mhz.html)

* **E4980A/AL Precision LCR Meter User's Guide**
    * **Creator:** Keysight Technologies
    * **Date:** October 2019
    * **Version/Reference:** Edition 16 (Part Number E4980-90230)
    * **Link:** [E4980A support page, keysight.com](https://www.keysight.com/us/en/support/E4980A/precision-lcr-meter-20-hz-2-mhz.html)
    * *Note: Includes the SCPI command reference.*

## **Novocontrol Technologies**

* **Alpha-A / Alpha-AN High Performance Frequency Analyzer – User's Manual**
    * **Creator:** Novocontrol Technologies GmbH & Co. KG
    * **Type:** User's Manual
    * **Subject:** Command reference and operating instructions for the Alpha-AN impedance analyzer and the ZG4 sample interface used by the broadband dielectric spectroscopy module.
    * *Note: This is the authoritative source for all proprietary GPIB commands used by the Alpha-AN module.*

* **Alpha analyzer: GPIB command example (web page)**
    * **Creator:** Novocontrol Technologies GmbH & Co. KG
    * **Link:** [Alpha Integrated Device, novocontrol.de](https://www.novocontrol.de/php/a_int_dev.php)
    * *Note: Shows the command sequence for one impedance point (`GFR=`, `ACV=`, `MST`, `ZRE?`). It does not replace the User's Manual.*

## **Stanford Research Systems**

* **Model SR830 DSP Lock-In Amplifier Manual**
    * **Creator:** Stanford Research Systems, Inc.
    * **Date:** October 2011
    * **Version/Reference:** Revision 2.5
    * **Link:** [PDF, thinksrs.com](https://www.thinksrs.com/downloads/pdfs/manuals/SR830m.pdf)

## **Cryogenic Control Systems (Cryo-con)**

* **Model 34 Cryogenic Temperature Controller User's Guide**
    * **Creator:** Cryogenic Control Systems, Inc.
    * **Date:** August 2006
    * **Version/Reference:** Edition 4
    * *Note: No official PDF was found online.*

## **Pfeiffer Vacuum**

* **TPG 361 / TPG 362 Communication Protocol**
    * **Creator:** Pfeiffer Vacuum GmbH
    * **Date:** August 2018
    * **Version/Reference:** BG 5510 BEN / D
    * **Link:** [PDF, ajvs.com (reseller copy)](https://www.ajvs.com/library/Pfeiffer_Operating_instructions_TPG361_TPG362_SingleGauge_DualGauge_Controller_Communication_Protocol.pdf)
