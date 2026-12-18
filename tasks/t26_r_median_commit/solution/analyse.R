# Revenu disponible median par departement (solution de reference de t26), en R de base :
# rien a installer, renv.lock fige la version de R.
d <- read.csv("donnees_communes.csv", colClasses = c(departement = "character"))
d <- d[!is.na(d$revenu_disponible), ]
res <- aggregate(revenu_disponible ~ departement, data = d, FUN = median)
names(res)[2] <- "revenu_median"
res$revenu_median <- round(res$revenu_median, 1)
write.csv(res, "revenu_median_departement.csv", row.names = FALSE)
