table_name	column_name	data_type	description
STORES_ALL	STR_ID	STRING - this is the id of the store, and it may contain more than STR_POS_ID.
STORES_ALL	STR_ADDR	STRING	
STORES_ALL	STR_ARC_SIGNED	STRING	
STORES_ALL	STR_CITY	STRING this is the name of the city of the store.	
STORES_ALL	STR_COUNTRY_NAME	STRING	
STORES_ALL	STR_MARKET	STRING	- this is the market (country) of the store. It is always good to report this with subregion, since one country may fall into different areas like China belong to both China/Taiwan and TR CHINA subregions
STORES_ALL	STR_NAME	STRING	
STORES_ALL	STR_REGION	STRING	- This is the region of the store like APAC, China/Taiwan, EMEA, etc. Its the higher level region of the store.
STORES_ALL	STR_RETAILER	STRING	- This is the retailer of the store, it can be a brand or a retailer group like LVMH, Kering, etc.
STORES_ALL	STR_POS_ID	This is the id of the point of sale.It should be used to join with transaction table: TRANS_ALL.TRX_POS_ID
STORES_ALL	STR_CATEGORY	This is the category of the store, B&M or ECOM	
STORES_ALL	STR_CATEGORY_V2	STRING	This is a lower level category of the ECOM stores:B&M E-Retailer,LP.com,Pure Player
STORES_ALL	STR_SUBREGION	STRING	- this is the subregion of the store, it can be a country or a wider region like ITALY, GERMANY, DM EUROPE / AFRICA,DM ASIA, etc
CONTACTS_ALL	CNT_ID	STRING	- This is the id of the contact, it should be used to join with transaction table: TRANS_ALL.CNT_ID
CONTACTS_ALL	CNT_SFCC_ACCOUNT_ID	STRING	
CONTACTS_ALL	CNT_CAPTURED	STRING	
CONTACTS_ALL	CNT_DAIGOU_FLAG	INT64	
CONTACTS_ALL	CNT_GENDER	STRING	
CONTACTS_ALL	CNT_REGISTR_DATE	DATE	
CONTACTS_ALL	CNT_RESIDENCE_COUNTRY_CODE	STRING	
CONTACTS_ALL	CNT_BIRTHDATE	DATE	
CONTACTS_ALL	CNT_AGE	INT64	
TRANS_ALL	CNT_ID	STRING	
TRANS_ALL	TRX_DATE	DATE	
TRANS_ALL	STR_POS_ID	STRING	- this is the id of the point of sale, it should be used to join with store table: STORES_ALL.STR_POS_ID
TRANS_ALL	STR_BA_ID	STRING	-this is the id of the Beauty Advisor, it should be used to join with BEAUTY_ADVISORS_ALL.BA_ID
TRANS_ALL	PRD_ID	STRING	- this is the id of the product, it should be used to join with product table: PRODUCTS_ALL.PRD_ID
TRANS_ALL	TRX_LOCAL_TOURIST	STRING	- this is the flag of the transaction, if it is a local (market of the client is the same as the market of the store), tourist, or Not available.
TRANS_ALL	TRX_SALES_QTY	INT64	- this is the quantity of the product sold.
TRANS_ALL	TRX_TYPE	STRING	- this is the type of the transaction, it can be a "SALES","RETURN","ZERO-TRANS".
TRANS_ALL	TRX_SALES_AMOUNT_CHF	FLOAT64	 - this is the sales amount in CHF.
PRODUCTS_ALL_LP	PRD_ID	STRING	This is the id of the product, it should be used to join with transaction table: TRANS_ALL.PRD_ID
PRODUCTS_ALL_LP	PRD_CATEGORY	STRING	
PRODUCTS_ALL_LP	PRD_SEGMENT	STRING	
PRODUCTS_ALL_LP	PRD_SPGR_D_LVL2_WO_VOLUME	STRING	- this is the official name of the product without volume. This is also called as the format of the product.
PRODUCTS_ALL_LP	PRD_PGR_LUXURY	STRING	
PRODUCTS_ALL_LP	PRD_SUBSEGMENT_V2_D_FINAL	STRING	
PRODUCTS_ALL_LP	PRD_PGR_D_2	STRING	
PRODUCTS_ALL_LP	PRD_SUBSUBSEGMENT_D_FINAL_COMP	STRING	
DIM_BA_BAS	BA_ID	STRING	- this is the id of the Beauty Advisor, it should be used to join with BEAUTY_ADVISORS_ALL.BA_ID
DIM_BA_BAS	BA_NAME	STRING	
