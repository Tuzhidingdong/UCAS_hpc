# Base-R batch smoke test; no external packages are required.
cat("R version:", R.version.string, "\n")
x <- c(1, 2, 3, 4, 5)
stopifnot(sum(x) == 15)
write.table(data.frame(x = x, x2 = x * x),
            file = "r-smoke-result.tsv",
            sep = "\t", row.names = FALSE, quote = FALSE)
cat("R_SMOKE_OK\n")
